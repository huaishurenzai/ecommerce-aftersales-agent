package io.github.aftersales.service.controller;

import io.github.aftersales.service.dto.PartialRefundRuleResponse;
import io.github.aftersales.service.service.RuleQueryService;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/api/rules")
public class RuleController {

    private final RuleQueryService ruleQueryService;

    public RuleController(RuleQueryService ruleQueryService) {
        this.ruleQueryService = ruleQueryService;
    }

    @io.github.aftersales.service.service.RateLimit
    @GetMapping("/partial-refund")
    public PartialRefundRuleResponse getPartialRefundRule() {
        return ruleQueryService.getPartialRefundRule();
    }
}
