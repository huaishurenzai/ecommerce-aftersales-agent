package io.github.aftersales.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import io.github.aftersales.service.domain.entity.OrderItemEntity;
import org.apache.ibatis.annotations.Mapper;

@Mapper
public interface OrderItemMapper extends BaseMapper<OrderItemEntity> {
}
