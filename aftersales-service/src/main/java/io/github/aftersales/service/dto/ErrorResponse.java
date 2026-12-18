package io.github.aftersales.service.dto;

import java.util.Map;

public record ErrorResponse(
        String errorCode,
        String message,
        String traceId,
        Map<String, Object> details) {
}
