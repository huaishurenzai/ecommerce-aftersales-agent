package io.github.aftersales.service.common;

import java.time.LocalDateTime;
import java.time.OffsetDateTime;
import java.time.ZoneOffset;

public final class TimeFormatters {

    public static final ZoneOffset CHINA_OFFSET = ZoneOffset.ofHours(8);

    private TimeFormatters() {
    }

    public static OffsetDateTime toChinaOffset(LocalDateTime dateTime) {
        return dateTime == null ? null : dateTime.atOffset(CHINA_OFFSET);
    }
}
