package io.github.aftersales.service.domain.entity;

import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import java.time.LocalDateTime;

@TableName("orders")
public class OrderEntity {

    @TableId("order_id")
    private String orderId;

    @TableField("user_id")
    private String userId;

    @TableField("status")
    private String status;

    @TableField("delivered_at")
    private LocalDateTime deliveredAt;

    @TableField("paid_amount_cents")
    private Long paidAmountCents;

    @TableField("refunded_amount_cents")
    private Long refundedAmountCents;

    @TableField("reserved_amount_cents")
    private Long reservedAmountCents;

    @TableField("created_at")
    private LocalDateTime createdAt;

    @TableField("updated_at")
    private LocalDateTime updatedAt;

    public long availableAmountCents() {
        long paid = paidAmountCents == null ? 0L : paidAmountCents;
        long refunded = refundedAmountCents == null ? 0L : refundedAmountCents;
        long reserved = reservedAmountCents == null ? 0L : reservedAmountCents;
        return paid - refunded - reserved;
    }

    public String getOrderId() {
        return orderId;
    }

    public void setOrderId(String orderId) {
        this.orderId = orderId;
    }

    public String getUserId() {
        return userId;
    }

    public void setUserId(String userId) {
        this.userId = userId;
    }

    public String getStatus() {
        return status;
    }

    public void setStatus(String status) {
        this.status = status;
    }

    public LocalDateTime getDeliveredAt() {
        return deliveredAt;
    }

    public void setDeliveredAt(LocalDateTime deliveredAt) {
        this.deliveredAt = deliveredAt;
    }

    public Long getPaidAmountCents() {
        return paidAmountCents;
    }

    public void setPaidAmountCents(Long paidAmountCents) {
        this.paidAmountCents = paidAmountCents;
    }

    public Long getRefundedAmountCents() {
        return refundedAmountCents;
    }

    public void setRefundedAmountCents(Long refundedAmountCents) {
        this.refundedAmountCents = refundedAmountCents;
    }

    public Long getReservedAmountCents() {
        return reservedAmountCents;
    }

    public void setReservedAmountCents(Long reservedAmountCents) {
        this.reservedAmountCents = reservedAmountCents;
    }

    public LocalDateTime getCreatedAt() {
        return createdAt;
    }

    public void setCreatedAt(LocalDateTime createdAt) {
        this.createdAt = createdAt;
    }

    public LocalDateTime getUpdatedAt() {
        return updatedAt;
    }

    public void setUpdatedAt(LocalDateTime updatedAt) {
        this.updatedAt = updatedAt;
    }
}
