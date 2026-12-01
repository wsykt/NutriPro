package com.health.config;

import org.junit.jupiter.api.Test;
import org.springframework.dao.OptimisticLockingFailureException;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import static org.junit.jupiter.api.Assertions.assertEquals;

class CandidateExceptionStatusTest {
    @Test void notFoundAndConflictKeepTheirHttpStatus() {
        GlobalExceptionHandler handler = new GlobalExceptionHandler();
        assertEquals(404, handler.handleStatus(new ResponseStatusException(HttpStatus.NOT_FOUND, "不存在")).getStatusCodeValue());
        assertEquals(409, handler.handleStatus(new ResponseStatusException(HttpStatus.CONFLICT, "刷新")).getStatusCodeValue());
        assertEquals(409, handler.handleOptimisticConflict(new OptimisticLockingFailureException("internal details")).getStatusCodeValue());
    }
}
