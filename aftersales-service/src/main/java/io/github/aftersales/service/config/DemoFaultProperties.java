package io.github.aftersales.service.config;

import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Component
@ConfigurationProperties(prefix = "aftersales.demo")
public class DemoFaultProperties {

    /**
     * 总开关：默认关闭，仅在 local / demo 等本地演示配置中开启，防止误用于生产环境。
     */
    private boolean enabled = false;

    /**
     * 创建工单事务真正提交后，延迟返回 HTTP 响应的毫秒数（用于复现“已提交但调用方超时”）。
     */
    private long postCommitDelayMs = 0L;

    /**
     * 是否对幂等重放（idempotentReplay=true）同样注入延迟，默认 false。
     */
    private boolean delayIdempotentReplay = false;

    public boolean isEnabled() {
        return enabled;
    }

    public void setEnabled(boolean enabled) {
        this.enabled = enabled;
    }

    public long getPostCommitDelayMs() {
        return postCommitDelayMs;
    }

    public void setPostCommitDelayMs(long postCommitDelayMs) {
        this.postCommitDelayMs = postCommitDelayMs;
    }

    public boolean isDelayIdempotentReplay() {
        return delayIdempotentReplay;
    }

    public void setDelayIdempotentReplay(boolean delayIdempotentReplay) {
        this.delayIdempotentReplay = delayIdempotentReplay;
    }

    public long effectivePostCommitDelayMs() {
        return enabled && postCommitDelayMs > 0 ? postCommitDelayMs : 0L;
    }
}
