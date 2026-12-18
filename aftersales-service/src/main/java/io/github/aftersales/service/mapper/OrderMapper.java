package io.github.aftersales.service.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import io.github.aftersales.service.domain.entity.OrderEntity;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;

@Mapper
public interface OrderMapper extends BaseMapper<OrderEntity> {

    @Select("SELECT * FROM orders WHERE order_id = #{orderId} FOR UPDATE")
    OrderEntity selectByIdForUpdate(@Param("orderId") String orderId);
}
