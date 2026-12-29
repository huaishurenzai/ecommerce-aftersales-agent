package io.github.aftersales.service.service;

import java.lang.annotation.*;

@Target(ElementType.METHOD)
@Retention(RetentionPolicy.RUNTIME)
public @interface RateLimit {
    String dimension() default "userId";
    int windowMs() default 1000;
    int max() default 200;
}
