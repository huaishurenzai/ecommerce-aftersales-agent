package io.github.aftersales.service.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import io.github.aftersales.service.common.ApiException;
import com.baomidou.mybatisplus.core.conditions.update.LambdaUpdateWrapper;
import io.github.aftersales.service.common.TimeFormatters;
import io.github.aftersales.service.common.TraceIdFilter;
import io.github.aftersales.service.config.DemoFaultProperties;
import io.github.aftersales.service.config.PartialRefundRuleProperties;
import io.github.aftersales.service.domain.entity.AftersalesTicketEntity;
import io.github.aftersales.service.domain.entity.OrderEntity;
import io.github.aftersales.service.domain.entity.OrderItemEntity;
import io.github.aftersales.service.domain.enums.RefundReasonCode;
import io.github.aftersales.service.domain.enums.ReviewDecision;
import io.github.aftersales.service.domain.enums.TicketAction;
import io.github.aftersales.service.domain.enums.TicketStatus;
import io.github.aftersales.service.dto.CreateTicketRequest;
import io.github.aftersales.service.dto.ReviewTicketRequest;
import io.github.aftersales.service.dto.TicketResponse;
import io.github.aftersales.service.dto.TicketResponse.OrderQuotaSnapshot;
import io.github.aftersales.service.mapper.AftersalesTicketMapper;
import io.github.aftersales.service.mapper.OrderItemMapper;
import io.github.aftersales.service.mapper.OrderMapper;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.ArrayList;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.UUID;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.util.StringUtils;

@Service
public class TicketService {

    private static final Logger log = LoggerFactory.getLogger(TicketService.class);
    private static final ZoneId CHINA_ZONE = ZoneId.of("Asia/Shanghai");
    private static final DateTimeFormatter TICKET_DATE_FORMAT = DateTimeFormatter.ofPattern("yyyyMMdd");

    private final OrderMapper orderMapper;
    private final OrderItemMapper orderItemMapper;
    private final AftersalesTicketMapper ticketMapper;
    private final PartialRefundRuleProperties ruleProperties;
    private final DemoFaultProperties demoFaultProperties;
    private final TransactionTemplate transactionTemplate;
    private final RefundOutbox refunds;
    private final RefundTraffic traffic;

    public TicketService(
            OrderMapper orderMapper,
            OrderItemMapper orderItemMapper,
            AftersalesTicketMapper ticketMapper,
            PartialRefundRuleProperties ruleProperties,
            DemoFaultProperties demoFaultProperties,
            RefundOutbox refunds,
            RefundTraffic traffic,
            TransactionTemplate transactionTemplate) {
        this.refunds = refunds;
        this.traffic = traffic;
        this.orderMapper = orderMapper;
        this.orderItemMapper = orderItemMapper;
        this.ticketMapper = ticketMapper;
        this.ruleProperties = ruleProperties;
        this.demoFaultProperties = demoFaultProperties;
        this.transactionTemplate = transactionTemplate;
    }

    public TicketResponse createTicket(CreateTicketRequest request) {
        validateCreateRequest(request);

        String requestId = request.requestId().trim();
        String userId = request.userId().trim();
        String orderId = request.orderId().trim();
        String orderItemId = request.orderItemId().trim();
        int applyQuantity = request.quantity();
        String reasonCode = request.reasonCode().trim().toUpperCase(Locale.ROOT);
        String reasonDetail = StringUtils.hasText(request.reasonDetail())
                ? request.reasonDetail().trim()
                : null;
        String requestHash = computeRequestHash(userId, orderId, orderItemId, applyQuantity, reasonCode);

        log.info(
                "Received create_ticket requestId={} userId={} orderId={} orderItemId={} qty={} reasonCode={}",
                requestId, userId, orderId, orderItemId, applyQuantity, reasonCode);

        // 在建单事务之外读取已提交的请求。并发首次提交仍由事务内复查与唯一索引处理。
        AftersalesTicketEntity committed = findTicketByRequestId(requestId);
        if (committed != null) {
            TicketResponse replay = handleExistingTicket(committed, requestHash, null);
            applyPostCommitDelay(replay);
            return replay;
        }
        traffic.admit(userId, requestId);
        TicketResponse response;
        try {
            response = transactionTemplate.execute(status -> createTicketInTransaction(
                    requestId, userId, orderId, orderItemId, applyQuantity, reasonCode, reasonDetail, requestHash));
        } catch (DuplicateKeyException ex) {
            // 触发唯一键冲突时，上面的事务已自动回滚（预占额度已撤销），此时在事务外重新查出已落库工单做幂等/冲突判定
            log.info("DuplicateKeyException on create_ticket requestId={}, loading existing ticket for idempotency check",
                    requestId);
            AftersalesTicketEntity existingTicket = findTicketByRequestId(requestId);
            if (existingTicket != null) {
                return handleExistingTicket(existingTicket, requestHash, null);
            }
            throw ex;
        }

        if (response != null) {
            log.info(
                    "Transaction COMMITTED create_ticket ticketId={} requestId={} orderId={} status={} amountCents={} idempotentReplay={}",
                    response.ticketId(),
                    response.requestId(),
                    response.orderId(),
                    response.status(),
                    response.refundAmountCents(),
                    response.idempotentReplay());
            applyPostCommitDelay(response);
        }
        return response;
    }

    private void applyPostCommitDelay(TicketResponse response) {
        long delayMs = demoFaultProperties.effectivePostCommitDelayMs();
        if (delayMs <= 0) {
            return;
        }
        if (response.idempotentReplay() && !demoFaultProperties.isDelayIdempotentReplay()) {
            return;
        }
        log.warn(
                "Injecting post-commit response delay {}ms ticketId={} requestId={}",
                delayMs, response.ticketId(), response.requestId());
        try {
            Thread.sleep(delayMs);
            log.info(
                    "Finished post-commit response delay {}ms ticketId={} requestId={}",
                    delayMs, response.ticketId(), response.requestId());
        } catch (InterruptedException ex) {
            Thread.currentThread().interrupt();
            log.warn(
                    "Post-commit response delay interrupted ticketId={} requestId={}",
                    response.ticketId(), response.requestId());
        }
    }

    private TicketResponse createTicketInTransaction(
            String requestId,
            String userId,
            String orderId,
            String orderItemId,
            int applyQuantity,
            String reasonCode,
            String reasonDetail,
            String requestHash) {
        // 1. 按订单加排他行锁（FOR UPDATE），串行化同一订单的并发退款申请
        //    注意：先加锁再查幂等记录，避免在 MySQL RR 隔离级别下提前开启 MVCC 快照读而看不到刚提交的同单工单
        OrderEntity order = orderMapper.selectByIdForUpdate(orderId);

        // 2. 幂等校验：按 requestId 查询是否已建单
        AftersalesTicketEntity existingTicket = findTicketByRequestId(requestId);
        if (existingTicket != null) {
            return handleExistingTicket(existingTicket, requestHash, order);
        }

        if (order == null) {
            throw new ApiException(
                    HttpStatus.NOT_FOUND,
                    "ORDER_NOT_FOUND",
                    "未找到订单: " + orderId,
                    Map.of("orderId", orderId));
        }
        if (!Objects.equals(order.getUserId(), userId)) {
            throw new ApiException(
                    HttpStatus.FORBIDDEN,
                    "ORDER_OWNERSHIP_MISMATCH",
                    "该订单不属于当前用户，无权发起售后申请",
                    Map.of("orderId", orderId, "userId", userId));
        }

        // 2. 校验订单状态与售后时效窗口
        if (!ruleProperties.getEligibleOrderStatuses().contains(order.getStatus())) {
            throw new ApiException(
                    HttpStatus.CONFLICT,
                    "ORDER_STATUS_NOT_ELIGIBLE",
                    "当前订单状态不允许申请部分退款: " + order.getStatus(),
                    Map.of(
                            "orderId", orderId,
                            "orderStatus", String.valueOf(order.getStatus()),
                            "eligibleOrderStatuses", ruleProperties.getEligibleOrderStatuses()));
        }

        LocalDateTime now = LocalDateTime.now(CHINA_ZONE);
        long daysSinceDelivered = calculateDaysSinceDelivered(order.getDeliveredAt(), now);
        if (order.getDeliveredAt() == null || daysSinceDelivered > ruleProperties.getAftersalesWindowDays()) {
            throw new ApiException(
                    HttpStatus.CONFLICT,
                    "AFTERSALES_WINDOW_EXPIRED",
                    "已超过 " + ruleProperties.getAftersalesWindowDays() + " 天售后申请时效",
                    Map.of(
                            "orderId", orderId,
                            "daysSinceDelivered", daysSinceDelivered,
                            "aftersalesWindowDays", ruleProperties.getAftersalesWindowDays()));
        }

        // 3. 校验商品明细归属与可退数量
        OrderItemEntity item = orderItemMapper.selectById(orderItemId);
        if (item == null || !Objects.equals(item.getOrderId(), orderId)) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "ORDER_ITEM_NOT_FOUND",
                    "订单中不存在该商品明细: " + orderItemId,
                    Map.of("orderId", orderId, "orderItemId", orderItemId));
        }

        int availableQuantity = item.availableQuantity();
        if (applyQuantity > availableQuantity) {
            Map<String, Object> details = new LinkedHashMap<>();
            details.put("orderId", orderId);
            details.put("orderItemId", orderItemId);
            details.put("requestedQuantity", applyQuantity);
            details.put("availableQuantity", availableQuantity);
            details.put("availableAmountCents", order.availableAmountCents());
            throw new ApiException(
                    HttpStatus.CONFLICT,
                    "INSUFFICIENT_REFUND_QUOTA",
                    "商品 " + item.getSkuId() + " 剩余可退数量为 " + availableQuantity + "，无法申请退 " + applyQuantity + " 件",
                    details);
        }

        // 4. 由 Java 后端权威计算本次申请退款金额（单位：分）
        long computedAmountCents = computeRefundAmountCents(item, applyQuantity, availableQuantity);
        long orderAvailableAmountCents = order.availableAmountCents();
        if (computedAmountCents <= 0 || computedAmountCents > orderAvailableAmountCents) {
            Map<String, Object> details = new LinkedHashMap<>();
            details.put("orderId", orderId);
            details.put("orderItemId", orderItemId);
            details.put("requestedQuantity", applyQuantity);
            details.put("computedAmountCents", computedAmountCents);
            details.put("availableAmountCents", orderAvailableAmountCents);
            throw new ApiException(
                    HttpStatus.CONFLICT,
                    "INSUFFICIENT_REFUND_QUOTA",
                    "订单剩余可退金额不足，无法完成本次退款申请",
                    details);
        }

        // 5. 判定自动通过还是进入人工审核
        List<String> reviewReasons = evaluateManualReviewReasons(
                computedAmountCents, reasonCode, daysSinceDelivered);
        boolean reviewRequired = !reviewReasons.isEmpty();
        String ticketStatus = reviewRequired
                ? TicketStatus.PENDING_REVIEW.name()
                : TicketStatus.APPROVED.name();
        String reviewReason = reviewRequired ? String.join(",", reviewReasons) : null;

        // 6. 同一事务内更新两级预占额度（明细级 + 订单级）
        item.setReservedQuantity(safeInt(item.getReservedQuantity()) + applyQuantity);
        item.setReservedAmountCents(safeLong(item.getReservedAmountCents()) + computedAmountCents);
        orderItemMapper.updateById(item);

        order.setReservedAmountCents(safeLong(order.getReservedAmountCents()) + computedAmountCents);
        orderMapper.updateById(order);

        // 7. 同一事务内写入售后工单（若此处抛异常，上面的预占更新会自动回滚）
        AftersalesTicketEntity ticket = new AftersalesTicketEntity();
        ticket.setTicketId(generateTicketId(now));
        ticket.setRequestId(requestId);
        ticket.setRequestHash(requestHash);
        ticket.setUserId(userId);
        ticket.setOrderId(orderId);
        ticket.setOrderItemId(orderItemId);
        ticket.setQuantity(applyQuantity);
        ticket.setRefundAmountCents(computedAmountCents);
        ticket.setReasonCode(reasonCode);
        ticket.setReasonDetail(reasonDetail);
        ticket.setStatus(ticketStatus);
        ticket.setReviewRequired(reviewRequired);
        ticket.setReviewReason(reviewReason);
        ticket.setTraceId(TraceIdFilter.currentTraceId(null));
        ticket.setCreatedAt(now);
        ticket.setUpdatedAt(now);

        ticketMapper.insert(ticket);
        refunds.recordApproval(ticket);

        return toTicketResponse(ticket, order, false);
    }

    public TicketResponse getTicketByRequestId(String requestId) {
        if (!StringUtils.hasText(requestId)) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "INVALID_REQUEST_PARAMETER",
                    "参数 requestId 不能为空",
                    Map.of("parameter", "requestId"));
        }

        String trimmedRequestId = requestId.trim();
        log.info("Lookup ticket by requestId={}", trimmedRequestId);
        AftersalesTicketEntity ticket = findTicketByRequestId(trimmedRequestId);
        if (ticket == null) {
            log.info("Lookup ticket miss requestId={}", trimmedRequestId);
            throw new ApiException(
                    HttpStatus.NOT_FOUND,
                    "TICKET_NOT_FOUND",
                    "未找到对应 requestId 的售后工单: " + requestId,
                    Map.of("requestId", requestId));
        }

        OrderEntity order = orderMapper.selectById(ticket.getOrderId());
        log.info(
                "Lookup ticket hit ticketId={} requestId={} status={}",
                ticket.getTicketId(), ticket.getRequestId(), ticket.getStatus());
        return toTicketResponse(ticket, order, false);
    }

    public TicketResponse getTicketById(String ticketId) {
        if (!StringUtils.hasText(ticketId)) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "INVALID_REQUEST_PARAMETER",
                    "参数 ticketId 不能为空",
                    Map.of("parameter", "ticketId"));
        }

        AftersalesTicketEntity ticket = ticketMapper.selectById(ticketId.trim());
        if (ticket == null) {
            throw new ApiException(
                    HttpStatus.NOT_FOUND,
                    "TICKET_NOT_FOUND",
                    "未找到售后工单: " + ticketId,
                    Map.of("ticketId", ticketId));
        }

        OrderEntity order = orderMapper.selectById(ticket.getOrderId());
        return toTicketResponse(ticket, order, false);
    }

    public TicketResponse reviewTicket(String ticketId, ReviewTicketRequest request) {
        requireText(ticketId, "ticketId");
        ReviewDecision decision = validateReviewRequest(request);
        String trimmedTicketId = ticketId.trim();
        String reviewer = request.reviewer().trim();
        String comment = StringUtils.hasText(request.comment()) ? request.comment().trim() : null;

        AftersalesTicketEntity initialTicket = ticketMapper.selectById(trimmedTicketId);
        if (initialTicket == null) {
            throw new ApiException(
                    HttpStatus.NOT_FOUND,
                    "TICKET_NOT_FOUND",
                    "未找到售后工单: " + trimmedTicketId,
                    Map.of("ticketId", trimmedTicketId));
        }

        return transactionTemplate.execute(status -> reviewTicketInTransaction(
                trimmedTicketId, initialTicket.getOrderId(), decision, reviewer, comment,
                request.version() == null ? initialTicket.getVersion() : request.version()));
    }

    public TicketResponse simulateRefund(String ticketId) {
        requireText(ticketId, "ticketId");
        String trimmedTicketId = ticketId.trim();

        AftersalesTicketEntity initialTicket = ticketMapper.selectById(trimmedTicketId);
        if (initialTicket == null) {
            throw new ApiException(
                    HttpStatus.NOT_FOUND,
                    "TICKET_NOT_FOUND",
                    "未找到售后工单: " + trimmedTicketId,
                    Map.of("ticketId", trimmedTicketId));
        }

        return transactionTemplate.execute(status -> simulateRefundInTransaction(
                trimmedTicketId, initialTicket.getOrderId(), false));
    }

    private TicketResponse reviewTicketInTransaction(
            String ticketId,
            String orderId,
            ReviewDecision decision,
            String reviewer,
            String comment, int expectedVersion) {
        OrderEntity order = decision == ReviewDecision.REJECT
                ? orderMapper.selectByIdForUpdate(orderId) : orderMapper.selectById(orderId);
        if (order == null) {
            throw new ApiException(
                    HttpStatus.NOT_FOUND,
                    "ORDER_NOT_FOUND",
                    "未找到订单: " + orderId,
                    Map.of("orderId", orderId));
        }

        AftersalesTicketEntity ticket = ticketMapper.selectById(ticketId);
        if (ticket == null) {
            throw new ApiException(
                    HttpStatus.NOT_FOUND,
                    "TICKET_NOT_FOUND",
                    "未找到售后工单: " + ticketId,
                    Map.of("ticketId", ticketId));
        }

        TicketStatus currentStatus = TicketStatus.fromValue(ticket.getStatus());
        TicketAction action = decision.toAction();
        TicketStatus nextStatus = transitionOrThrow(ticketId, currentStatus, action);

        LocalDateTime now = LocalDateTime.now(CHINA_ZONE);
        ticket.setStatus(nextStatus.name());
        ticket.setReviewer(reviewer);
        ticket.setReviewComment(comment);
        ticket.setReviewedAt(now);
        ticket.setUpdatedAt(now);
        ticket.setVersion(expectedVersion + 1);
        int changed = ticketMapper.update(ticket, new LambdaUpdateWrapper<AftersalesTicketEntity>()
                .eq(AftersalesTicketEntity::getTicketId, ticketId)
                .eq(AftersalesTicketEntity::getStatus, TicketStatus.PENDING_REVIEW.name())
                .eq(AftersalesTicketEntity::getVersion, expectedVersion));
        if (changed != 1) {
            throw new ApiException(HttpStatus.CONFLICT, "REVIEW_CONFLICT",
                    "工单已更新，请重新读取后审核", Map.of("ticketId", ticketId));
        }

        if (decision == ReviewDecision.REJECT) {
            releaseReservedQuota(order, ticket);
        } else {
            refunds.recordApproval(ticket);
        }

        return toTicketResponse(ticket, order, false);
    }

    void refundFromOutbox(String ticketId, String orderId) {
        simulateRefundInTransaction(ticketId, orderId, true);
    }

    private TicketResponse simulateRefundInTransaction(String ticketId, String orderId, boolean delivery) {
        OrderEntity order = orderMapper.selectByIdForUpdate(orderId);
        if (order == null) {
            throw new ApiException(
                    HttpStatus.NOT_FOUND,
                    "ORDER_NOT_FOUND",
                    "未找到订单: " + orderId,
                    Map.of("orderId", orderId));
        }

        AftersalesTicketEntity ticket = ticketMapper.selectById(ticketId);
        if (ticket == null) {
            throw new ApiException(
                    HttpStatus.NOT_FOUND,
                    "TICKET_NOT_FOUND",
                    "未找到售后工单: " + ticketId,
                    Map.of("ticketId", ticketId));
        }

        TicketStatus currentStatus = TicketStatus.fromValue(ticket.getStatus());
        if (delivery && currentStatus == TicketStatus.REFUNDED) {
            return toTicketResponse(ticket, order, false);
        }
        TicketStatus nextStatus = transitionOrThrow(ticketId, currentStatus, TicketAction.SIMULATE_REFUND);

        LocalDateTime now = LocalDateTime.now(CHINA_ZONE);
        ticket.setStatus(nextStatus.name());
        ticket.setRefundedAt(now);
        ticket.setUpdatedAt(now);
        ticket.setVersion(ticket.getVersion() + 1);
        ticketMapper.updateById(ticket);

        convertReservedToRefundedQuota(order, ticket);

        return toTicketResponse(ticket, order, false);
    }

    private TicketStatus transitionOrThrow(String ticketId, TicketStatus currentStatus, TicketAction action) {
        return currentStatus.nextStatus(action).orElseThrow(() -> {
            Map<String, Object> details = new LinkedHashMap<>();
            details.put("ticketId", ticketId);
            details.put("currentStatus", currentStatus.name());
            details.put("attemptedAction", action.name());
            details.put("targetStatus", action.targetStatus().name());
            details.put("allowedActions", currentStatus.allowedActionNames());
            return new ApiException(
                    HttpStatus.CONFLICT,
                    "INVALID_TICKET_STATUS_TRANSITION",
                    "工单当前状态为 " + currentStatus.name() + "，不允许执行 " + action.name() + " 操作",
                    details);
        });
    }

    private void releaseReservedQuota(OrderEntity order, AftersalesTicketEntity ticket) {
        OrderItemEntity item = orderItemMapper.selectById(ticket.getOrderItemId());
        if (item == null) {
            throw new IllegalStateException("Order item not found while releasing quota: " + ticket.getOrderItemId());
        }

        int qty = safeInt(ticket.getQuantity());
        long amount = safeLong(ticket.getRefundAmountCents());

        int nextItemReservedQty = safeInt(item.getReservedQuantity()) - qty;
        long nextItemReservedAmt = safeLong(item.getReservedAmountCents()) - amount;
        long nextOrderReservedAmt = safeLong(order.getReservedAmountCents()) - amount;
        if (nextItemReservedQty < 0 || nextItemReservedAmt < 0 || nextOrderReservedAmt < 0) {
            throw new IllegalStateException("Reserved quota underflow while rejecting ticket: " + ticket.getTicketId());
        }

        item.setReservedQuantity(nextItemReservedQty);
        item.setReservedAmountCents(nextItemReservedAmt);
        orderItemMapper.updateById(item);

        order.setReservedAmountCents(nextOrderReservedAmt);
        orderMapper.updateById(order);
    }

    private void convertReservedToRefundedQuota(OrderEntity order, AftersalesTicketEntity ticket) {
        OrderItemEntity item = orderItemMapper.selectById(ticket.getOrderItemId());
        if (item == null) {
            throw new IllegalStateException("Order item not found while completing refund: " + ticket.getOrderItemId());
        }

        int qty = safeInt(ticket.getQuantity());
        long amount = safeLong(ticket.getRefundAmountCents());

        int nextItemReservedQty = safeInt(item.getReservedQuantity()) - qty;
        long nextItemReservedAmt = safeLong(item.getReservedAmountCents()) - amount;
        long nextOrderReservedAmt = safeLong(order.getReservedAmountCents()) - amount;
        if (nextItemReservedQty < 0 || nextItemReservedAmt < 0 || nextOrderReservedAmt < 0) {
            throw new IllegalStateException("Reserved quota underflow while refunding ticket: " + ticket.getTicketId());
        }

        item.setReservedQuantity(nextItemReservedQty);
        item.setRefundedQuantity(safeInt(item.getRefundedQuantity()) + qty);
        item.setReservedAmountCents(nextItemReservedAmt);
        item.setRefundedAmountCents(safeLong(item.getRefundedAmountCents()) + amount);
        orderItemMapper.updateById(item);

        order.setReservedAmountCents(nextOrderReservedAmt);
        order.setRefundedAmountCents(safeLong(order.getRefundedAmountCents()) + amount);
        orderMapper.updateById(order);
    }

    private ReviewDecision validateReviewRequest(ReviewTicketRequest request) {
        if (request == null) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "INVALID_REQUEST_PARAMETER",
                    "请求体不能为空");
        }
        requireText(request.decision(), "decision");
        requireText(request.reviewer(), "reviewer");
        try {
            return ReviewDecision.parse(request.decision());
        } catch (IllegalArgumentException ex) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "INVALID_REQUEST_PARAMETER",
                    "不支持的审核结论 decision: " + request.decision() + "，仅支持 APPROVE 或 REJECT",
                    Map.of("parameter", "decision", "value", request.decision()));
        }
    }

    private AftersalesTicketEntity findTicketByRequestId(String requestId) {
        return ticketMapper.selectOne(
                new LambdaQueryWrapper<AftersalesTicketEntity>()
                        .eq(AftersalesTicketEntity::getRequestId, requestId));
    }

    private TicketResponse handleExistingTicket(
            AftersalesTicketEntity existingTicket,
            String requestHash,
            OrderEntity lockedOrder) {
        if (!Objects.equals(existingTicket.getRequestHash(), requestHash)) {
            Map<String, Object> details = new LinkedHashMap<>();
            details.put("requestId", existingTicket.getRequestId());
            details.put("existingTicketId", existingTicket.getTicketId());
            throw new ApiException(
                    HttpStatus.CONFLICT,
                    "IDEMPOTENCY_CONFLICT",
                    "相同的 requestId 携带了不同的请求内容，拒绝重复处理",
                    details);
        }

        OrderEntity order = (lockedOrder != null && Objects.equals(lockedOrder.getOrderId(), existingTicket.getOrderId()))
                ? lockedOrder
                : orderMapper.selectById(existingTicket.getOrderId());
        return toTicketResponse(existingTicket, order, true);
    }

    private void validateCreateRequest(CreateTicketRequest request) {
        if (request == null) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "INVALID_REQUEST_PARAMETER",
                    "请求体不能为空");
        }
        requireText(request.requestId(), "requestId");
        requireText(request.userId(), "userId");
        requireText(request.orderId(), "orderId");
        requireText(request.orderItemId(), "orderItemId");
        requireText(request.reasonCode(), "reasonCode");

        if (request.quantity() == null || request.quantity() < 1) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "INVALID_REQUEST_PARAMETER",
                    "申请退款数量 quantity 必须为大于等于 1 的整数",
                    Map.of("parameter", "quantity"));
        }

        String normalizedReason = request.reasonCode().trim().toUpperCase(Locale.ROOT);
        try {
            RefundReasonCode.valueOf(normalizedReason);
        } catch (IllegalArgumentException ex) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "INVALID_REQUEST_PARAMETER",
                    "不支持的退款原因 reasonCode: " + request.reasonCode(),
                    Map.of("parameter", "reasonCode", "value", request.reasonCode()));
        }
    }

    private void requireText(String value, String fieldName) {
        if (!StringUtils.hasText(value)) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "INVALID_REQUEST_PARAMETER",
                    "参数 " + fieldName + " 不能为空",
                    Map.of("parameter", fieldName));
        }
    }

    private long calculateDaysSinceDelivered(LocalDateTime deliveredAt, LocalDateTime now) {
        if (deliveredAt == null) {
            return Long.MAX_VALUE;
        }
        long days = ChronoUnit.DAYS.between(deliveredAt.toLocalDate(), now.toLocalDate());
        return Math.max(0L, days);
    }

    private long computeRefundAmountCents(OrderItemEntity item, int applyQuantity, int availableQuantity) {
        if (applyQuantity == availableQuantity) {
            return item.availableAmountCents();
        }
        return safeLong(item.getUnitPriceCents()) * applyQuantity;
    }

    private List<String> evaluateManualReviewReasons(
            long computedAmountCents,
            String reasonCode,
            long daysSinceDelivered) {
        List<String> reasons = new ArrayList<>();
        if (computedAmountCents > ruleProperties.getAutoApproveMaxAmountCents()) {
            reasons.add("R1_HIGH_AMOUNT");
        }
        if (ruleProperties.getManualReviewReasonCodes().contains(reasonCode)) {
            reasons.add("R2_SENSITIVE_REASON");
        }
        if (daysSinceDelivered > ruleProperties.getAutoApproveMaxDaysSinceDelivered()) {
            reasons.add("R3_EXTENDED_WINDOW");
        }
        return reasons;
    }

    private String generateTicketId(LocalDateTime now) {
        String suffix = UUID.randomUUID().toString().replace("-", "").substring(0, 8).toUpperCase(Locale.ROOT);
        return "TKT-" + now.format(TICKET_DATE_FORMAT) + "-" + suffix;
    }

    private String computeRequestHash(
            String userId,
            String orderId,
            String orderItemId,
            int quantity,
            String reasonCode) {
        String canonical = String.join("|", userId, orderId, orderItemId, String.valueOf(quantity), reasonCode);
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] hash = digest.digest(canonical.getBytes(StandardCharsets.UTF_8));
            return HexFormat.of().formatHex(hash);
        } catch (NoSuchAlgorithmException ex) {
            throw new IllegalStateException("SHA-256 algorithm not available", ex);
        }
    }

    protected TicketResponse toTicketResponse(
            AftersalesTicketEntity ticket,
            OrderEntity order,
            boolean idempotentReplay) {
        OrderQuotaSnapshot quotaSnapshot = order == null ? null : new OrderQuotaSnapshot(
                safeLong(order.getPaidAmountCents()),
                safeLong(order.getRefundedAmountCents()),
                safeLong(order.getReservedAmountCents()),
                order.availableAmountCents());

        return new TicketResponse(
                ticket.getTicketId(),
                ticket.getRequestId(),
                ticket.getOrderId(),
                ticket.getOrderItemId(),
                safeInt(ticket.getQuantity()),
                safeLong(ticket.getRefundAmountCents()),
                ticket.getReasonCode(),
                ticket.getReasonDetail(),
                ticket.getStatus(),
                Boolean.TRUE.equals(ticket.getReviewRequired()),
                ticket.getReviewReason(),
                ticket.getReviewer(),
                ticket.getReviewComment(),
                TimeFormatters.toChinaOffset(ticket.getReviewedAt()),
                TimeFormatters.toChinaOffset(ticket.getRefundedAt()),
                idempotentReplay,
                quotaSnapshot,
                ticket.getTraceId(),
                TimeFormatters.toChinaOffset(ticket.getCreatedAt()), ticket.getVersion());
    }

    private long safeLong(Long value) {
        return value == null ? 0L : value;
    }

    private int safeInt(Integer value) {
        return value == null ? 0 : value;
    }
}
