package io.github.aftersales.service.config;

import java.util.List;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Component
@ConfigurationProperties(prefix = "aftersales.rules.partial-refund")
public class PartialRefundRuleProperties {

    private int aftersalesWindowDays = 15;
    private long autoApproveMaxAmountCents = 10000L;
    private int autoApproveMaxDaysSinceDelivered = 7;
    private List<String> manualReviewReasonCodes = List.of("DAMAGED", "QUALITY_ISSUE");
    private List<String> eligibleOrderStatuses = List.of("DELIVERED", "COMPLETED");

    public int getAftersalesWindowDays() {
        return aftersalesWindowDays;
    }

    public void setAftersalesWindowDays(int aftersalesWindowDays) {
        this.aftersalesWindowDays = aftersalesWindowDays;
    }

    public long getAutoApproveMaxAmountCents() {
        return autoApproveMaxAmountCents;
    }

    public void setAutoApproveMaxAmountCents(long autoApproveMaxAmountCents) {
        this.autoApproveMaxAmountCents = autoApproveMaxAmountCents;
    }

    public int getAutoApproveMaxDaysSinceDelivered() {
        return autoApproveMaxDaysSinceDelivered;
    }

    public void setAutoApproveMaxDaysSinceDelivered(int autoApproveMaxDaysSinceDelivered) {
        this.autoApproveMaxDaysSinceDelivered = autoApproveMaxDaysSinceDelivered;
    }

    public List<String> getManualReviewReasonCodes() {
        return manualReviewReasonCodes;
    }

    public void setManualReviewReasonCodes(List<String> manualReviewReasonCodes) {
        this.manualReviewReasonCodes = manualReviewReasonCodes;
    }

    public List<String> getEligibleOrderStatuses() {
        return eligibleOrderStatuses;
    }

    public void setEligibleOrderStatuses(List<String> eligibleOrderStatuses) {
        this.eligibleOrderStatuses = eligibleOrderStatuses;
    }
}
