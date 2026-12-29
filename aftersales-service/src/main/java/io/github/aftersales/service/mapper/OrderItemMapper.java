package io.github.aftersales.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import io.github.aftersales.service.domain.entity.OrderItemEntity;
import org.apache.ibatis.annotations.Mapper;

@Mapper
public interface OrderItemMapper extends BaseMapper<OrderItemEntity> {
    @org.apache.ibatis.annotations.Select("SELECT * FROM order_items WHERE order_item_id=#{id} FOR UPDATE")
    OrderItemEntity lockItem(String id);
}
