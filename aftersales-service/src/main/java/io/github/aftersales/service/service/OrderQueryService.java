package io.github.aftersales.service.service;

import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import io.github.aftersales.service.common.ApiException;
import io.github.aftersales.service.common.TimeFormatters;
import io.github.aftersales.service.domain.entity.AftersalesTicketEntity;
import io.github.aftersales.service.domain.entity.OrderEntity;
import io.github.aftersales.service.domain.entity.OrderItemEntity;
import io.github.aftersales.service.dto.OrderDetailResponse;
import io.github.aftersales.service.dto.OrderDetailResponse.OrderItemResponse;
import io.github.aftersales.service.dto.OrderSummaryResponse;
import io.github.aftersales.service.dto.RefundHistoryResponse;
import io.github.aftersales.service.dto.RefundHistoryResponse.RefundHistoryTicketItem;
import io.github.aftersales.service.mapper.AftersalesTicketMapper;
import io.github.aftersales.service.mapper.OrderItemMapper;
import io.github.aftersales.service.mapper.OrderMapper;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.stream.Collectors;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.util.StringUtils;

@Service
public class OrderQueryService {

    private final RefundTraffic traffic;
    private final OrderMapper orderMapper;
    private final OrderItemMapper orderItemMapper;
    private final AftersalesTicketMapper ticketMapper;

    public OrderQueryService(
            OrderMapper orderMapper,
            OrderItemMapper orderItemMapper,
            AftersalesTicketMapper ticketMapper, RefundTraffic traffic) {
        this.traffic = traffic;
        this.orderMapper = orderMapper;
        this.orderItemMapper = orderItemMapper;
        this.ticketMapper = ticketMapper;
    }

    public List<OrderSummaryResponse> listUserOrders(String userId) {
        validateUserId(userId);

        List<OrderEntity> orders = orderMapper.selectList(
                new LambdaQueryWrapper<OrderEntity>()
                        .eq(OrderEntity::getUserId, userId)
                        .orderByDesc(OrderEntity::getDeliveredAt)
                        .orderByAsc(OrderEntity::getOrderId));

        if (orders.isEmpty()) {
            return Collections.emptyList();
        }

        List<String> orderIds = orders.stream()
                .map(OrderEntity::getOrderId)
                .toList();

        List<OrderItemEntity> allItems = orderItemMapper.selectList(
                new LambdaQueryWrapper<OrderItemEntity>()
                        .in(OrderItemEntity::getOrderId, orderIds)
                        .orderByAsc(OrderItemEntity::getOrderItemId));

        Map<String, List<String>> productNamesByOrderId = allItems.stream()
                .collect(Collectors.groupingBy(
                        OrderItemEntity::getOrderId,
                        LinkedHashMap::new,
                        Collectors.mapping(OrderItemEntity::getProductName, Collectors.toList())));

        return orders.stream()
                .map(order -> new OrderSummaryResponse(
                        order.getOrderId(),
                        order.getUserId(),
                        order.getStatus(),
                        TimeFormatters.toChinaOffset(order.getDeliveredAt()),
                        safeLong(order.getPaidAmountCents()),
                        safeLong(order.getRefundedAmountCents()),
                        safeLong(order.getReservedAmountCents()),
                        order.availableAmountCents(),
                        productNamesByOrderId.getOrDefault(order.getOrderId(), Collections.emptyList())))
                .toList();
    }

    public OrderDetailResponse getOrderDetail(String orderId, String userId) {
        validateUserId(userId);
        OrderEntity order = requireOwnedOrder(orderId, userId);

        List<OrderItemEntity> items = orderItemMapper.selectList(
                new LambdaQueryWrapper<OrderItemEntity>()
                        .eq(OrderItemEntity::getOrderId, orderId)
                        .orderByAsc(OrderItemEntity::getOrderItemId));

        List<OrderItemResponse> itemResponses = items.stream()
                .map(item -> new OrderItemResponse(
                        item.getOrderItemId(),
                        item.getSkuId(),
                        item.getProductName(),
                        safeLong(item.getUnitPriceCents()),
                        safeInt(item.getQuantity()),
                        safeInt(item.getRefundedQuantity()),
                        safeInt(item.getReservedQuantity()),
                        item.availableQuantity(),
                        safeLong(item.getPaidAmountCents()),
                        safeLong(item.getRefundedAmountCents()),
                        safeLong(item.getReservedAmountCents()),
                        item.availableAmountCents()))
                .toList();

        return new OrderDetailResponse(
                order.getOrderId(),
                order.getUserId(),
                order.getStatus(),
                TimeFormatters.toChinaOffset(order.getDeliveredAt()),
                safeLong(order.getPaidAmountCents()),
                safeLong(order.getRefundedAmountCents()),
                safeLong(order.getReservedAmountCents()),
                order.availableAmountCents(),
                itemResponses);
    }

    private Map<String, String> productNames(String orderId) {
        List<OrderItemEntity> items = orderItemMapper.selectList(
                new LambdaQueryWrapper<OrderItemEntity>()
                        .eq(OrderItemEntity::getOrderId, orderId));

        return items.stream()
                .collect(Collectors.toMap(
                        OrderItemEntity::getOrderItemId,
                        OrderItemEntity::getProductName,
                        (a, b) -> a));
    }

    public RefundHistoryResponse getRefundHistory(String orderId, String userId) {
        validateUserId(userId);
        basic(orderId, userId);

        Map<String, String> productNameByItemId = traffic.names(userId, orderId, () -> productNames(orderId));

        List<AftersalesTicketEntity> tickets = ticketMapper.selectList(
                new LambdaQueryWrapper<AftersalesTicketEntity>()
                        .eq(AftersalesTicketEntity::getOrderId, orderId)
                        .orderByAsc(AftersalesTicketEntity::getCreatedAt)
                        .orderByAsc(AftersalesTicketEntity::getTicketId));

        List<RefundHistoryTicketItem> ticketItems = tickets.stream()
                .map(ticket -> new RefundHistoryTicketItem(
                        ticket.getTicketId(),
                        ticket.getRequestId(),
                        ticket.getOrderItemId(),
                        productNameByItemId.getOrDefault(ticket.getOrderItemId(), ""),
                        safeInt(ticket.getQuantity()),
                        safeLong(ticket.getRefundAmountCents()),
                        ticket.getReasonCode(),
                        ticket.getReasonDetail(),
                        ticket.getStatus(),
                        TimeFormatters.toChinaOffset(ticket.getCreatedAt())))
                .toList();

        return new RefundHistoryResponse(orderId, ticketItems);
    }

    public record Basic(String userId, String status, String deliveredAt) {}

    public Basic basic(String orderId, String userId) {
        validateUserId(userId);
        Basic result = traffic.cached("refund:basic:" + orderId, Basic.class, () -> {
            var order = orderMapper.selectById(orderId);
            return order == null ? null : new Basic(order.getUserId(), order.getStatus(),
                    order.getDeliveredAt()==null ? null : TimeFormatters.toChinaOffset(order.getDeliveredAt()).toString());
        });
        if (result == null) throw new ApiException(HttpStatus.NOT_FOUND, "ORDER_NOT_FOUND", "未找到订单");
        if (!userId.equals(result.userId()))
            throw new ApiException(HttpStatus.FORBIDDEN, "ORDER_OWNERSHIP_MISMATCH", "该订单不属于当前用户");
        return result;
    }

    private OrderEntity requireOwnedOrder(String orderId, String userId) {
        OrderEntity order = orderMapper.selectById(orderId);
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
                    "该订单不属于当前用户，无权查看",
                    Map.of("orderId", orderId, "userId", userId));
        }
        return order;
    }

    private void validateUserId(String userId) {
        if (!StringUtils.hasText(userId)) {
            throw new ApiException(
                    HttpStatus.BAD_REQUEST,
                    "INVALID_REQUEST_PARAMETER",
                    "参数 userId 不能为空",
                    Map.of("parameter", "userId"));
        }
    }

    private long safeLong(Long value) {
        return value == null ? 0L : value;
    }

    private int safeInt(Integer value) {
        return value == null ? 0 : value;
    }
}
