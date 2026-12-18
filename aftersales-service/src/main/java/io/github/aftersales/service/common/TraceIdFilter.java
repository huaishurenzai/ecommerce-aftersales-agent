package io.github.aftersales.service.common;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import java.io.IOException;
import java.util.UUID;
import org.slf4j.MDC;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.stereotype.Component;
import org.springframework.util.StringUtils;
import org.springframework.web.filter.OncePerRequestFilter;

@Component
@Order(Ordered.HIGHEST_PRECEDENCE)
public class TraceIdFilter extends OncePerRequestFilter {

    public static final String TRACE_ID_HEADER = "X-Trace-Id";
    public static final String TRACE_ID_ATTR = "traceId";

    @Override
    protected void doFilterInternal(
            HttpServletRequest request,
            HttpServletResponse response,
            FilterChain filterChain) throws ServletException, IOException {
        String incoming = request.getHeader(TRACE_ID_HEADER);
        String traceId = StringUtils.hasText(incoming)
                ? incoming.trim()
                : "trc-" + UUID.randomUUID().toString().replace("-", "").substring(0, 16);

        request.setAttribute(TRACE_ID_ATTR, traceId);
        response.setHeader(TRACE_ID_HEADER, traceId);
        MDC.put(TRACE_ID_ATTR, traceId);
        try {
            filterChain.doFilter(request, response);
        } finally {
            MDC.remove(TRACE_ID_ATTR);
        }
    }

    public static String currentTraceId(HttpServletRequest request) {
        if (request != null) {
            Object attr = request.getAttribute(TRACE_ID_ATTR);
            if (attr instanceof String value && StringUtils.hasText(value)) {
                return value;
            }
        }
        String mdc = MDC.get(TRACE_ID_ATTR);
        return StringUtils.hasText(mdc) ? mdc : "trc-unknown";
    }
}
