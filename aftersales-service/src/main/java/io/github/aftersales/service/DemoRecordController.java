package io.github.aftersales.service;

import org.springframework.context.annotation.Profile;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RestController;

@Profile("local")
@RestController
public class DemoRecordController {

    private final DemoRecordMapper mapper;

    public DemoRecordController(DemoRecordMapper mapper) {
        this.mapper = mapper;
    }

    @GetMapping("/api/demo-records/{id}")
    public ResponseEntity<DemoRecord> findById(@PathVariable long id) {
        DemoRecord record = mapper.selectById(id);
        return record == null ? ResponseEntity.notFound().build() : ResponseEntity.ok(record);
    }
}
