package io.github.aftersales.service.domain.entity;

import com.baomidou.mybatisplus.annotation.TableField;
import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import java.time.LocalDateTime;

@TableName("order_items")
public class OrderItemEntity {

    private int version;

    public int getVersion() { return version; }
    public void setVersion(int version) { this.version = version; }

    @TableId("order_item_id")
    private String orderItemId;

    @TableField("order_id")
    private String orderId;

    @TableField("sku_id")
    private String skuId;

    @TableField("product_name")
    private String productName;

    @TableField("unit_price_cents")
    private Long unitPriceCents;

    @TableField("quantity")
    private Integer quantity;

    @TableField("refunded_quantity")
    private Integer refundedQuantity;

    @TableField("reserved_quantity")
    private Integer reservedQuantity;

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

    public int availableQuantity() {
        int total = quantity == null ? 0 : quantity;
        int refunded = refundedQuantity == null ? 0 : refundedQuantity;
        int reserved = reservedQuantity == null ? 0 : reservedQuantity;
        return total - refunded - reserved;
    }

    public long availableAmountCents() {
        long paid = paidAmountCents == null ? 0L : paidAmountCents;
        long refunded = refundedAmountCents == null ? 0L : refundedAmountCents;
        long reserved = reservedAmountCents == null ? 0L : reservedAmountCents;
        return paid - refunded - reserved;
    }

    public String getOrderItemId() {
        return orderItemId;
    }

    public void setOrderItemId(String orderItemId) {
        this.orderItemId = orderItemId;
    }

    public String getOrderId() {
        return orderId;
    }

    public void setOrderId(String orderId) {
        this.orderId = orderId;
    }

    public String getSkuId() {
        return skuId;
    }

    public void setSkuId(String skuId) {
        this.skuId = skuId;
    }

    public String getProductName() {
        return productName;
    }

    public void setProductName(String productName) {
        this.productName = productName;
    }

    public Long getUnitPriceCents() {
        return unitPriceCents;
    }

    public void setUnitPriceCents(Long unitPriceCents) {
        this.unitPriceCents = unitPriceCents;
    }

    public Integer getQuantity() {
        return quantity;
    }

    public void setQuantity(Integer quantity) {
        this.quantity = quantity;
    }

    public Integer getRefundedQuantity() {
        return refundedQuantity;
    }

    public void setRefundedQuantity(Integer refundedQuantity) {
        this.refundedQuantity = refundedQuantity;
    }

    public Integer getReservedQuantity() {
        return reservedQuantity;
    }

    public void setReservedQuantity(Integer reservedQuantity) {
        this.reservedQuantity = reservedQuantity;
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
