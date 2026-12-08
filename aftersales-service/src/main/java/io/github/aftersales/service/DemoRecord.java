package io.github.aftersales.service;

import com.baomidou.mybatisplus.annotation.TableName;

@TableName("demo_record")
public record DemoRecord(Long id, String message) {
}
