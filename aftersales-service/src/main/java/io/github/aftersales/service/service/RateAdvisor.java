package io.github.aftersales.service.service;

import io.github.aftersales.service.dto.CreateTicketRequest;
import java.util.UUID;
import org.aopalliance.intercept.MethodInterceptor;
import org.springframework.aop.support.DefaultPointcutAdvisor;
import org.springframework.aop.support.annotation.AnnotationMatchingPointcut;
import org.springframework.beans.factory.config.BeanDefinition;
import org.springframework.context.annotation.*;

@Configuration
class RateAdvisor {
    @Bean
    @Role(BeanDefinition.ROLE_INFRASTRUCTURE)
    static DefaultPointcutAdvisor rateLimitAdvisor(org.springframework.beans.factory.ObjectProvider<RefundTraffic> traffic) {
        MethodInterceptor advice = invocation -> {
            var method = invocation.getMethod();
            var limit = method.getAnnotation(RateLimit.class);
            String id = "shared";
            for (int i=0; i<method.getParameterCount(); i++) {
                var arg = invocation.getArguments()[i];
                if (arg instanceof CreateTicketRequest r)
                    id = "orderId".equals(limit.dimension()) ? r.orderId() : r.userId();
                else if (arg instanceof RefundApproval.Consent consent) id = consent.orderId();
                else if (method.getParameters()[i].getName().equals(limit.dimension())) id = String.valueOf(arg);
            }
            traffic.getObject().check(method.getName()+":"+id, UUID.randomUUID().toString(), limit.max(), limit.windowMs());
            return invocation.proceed();
        };
        return new DefaultPointcutAdvisor(AnnotationMatchingPointcut.forMethodAnnotation(RateLimit.class), advice);
    }
}
