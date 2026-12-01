package com.health.config;

import com.health.security.JwtFilter;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.http.HttpMethod;
import org.springframework.security.config.annotation.method.configuration.EnableGlobalMethodSecurity;
import org.springframework.security.config.annotation.web.builders.HttpSecurity;
import org.springframework.security.config.annotation.web.configuration.EnableWebSecurity;
import org.springframework.security.config.http.SessionCreationPolicy;
import org.springframework.security.crypto.bcrypt.BCryptPasswordEncoder;
import org.springframework.security.crypto.password.PasswordEncoder;
import org.springframework.security.web.SecurityFilterChain;
import org.springframework.security.web.authentication.UsernamePasswordAuthenticationFilter;
import org.springframework.web.cors.CorsConfiguration;
import org.springframework.web.cors.CorsConfigurationSource;
import org.springframework.web.cors.UrlBasedCorsConfigurationSource;

import java.util.Arrays;

@Configuration
@EnableWebSecurity
@EnableGlobalMethodSecurity(prePostEnabled = true)
public class SecurityConfig {

    private final JwtFilter jwtFilter;

    public SecurityConfig(JwtFilter jwtFilter) {
        this.jwtFilter = jwtFilter;
    }

    @Bean
    public SecurityFilterChain filterChain(HttpSecurity http) throws Exception {
        http
            .cors().and()
            .csrf().disable()
            .sessionManagement().sessionCreationPolicy(SessionCreationPolicy.STATELESS)
            .and()
            .authorizeRequests()
                .antMatchers("/api/auth/**").permitAll()
                // 健康检查必须免认证：服务挂了也要能查
                .antMatchers("/api/health", "/api/health/**").permitAll()
                .antMatchers("/api/preview/**").permitAll()
                // AI 服务专属内部工具端点（P1 工具回拉）：不走 JWT，
                // 由 InternalToolsController 自行校验 X-Internal-Token（密钥空则拒绝）。
                .antMatchers("/api/internal/**").permitAll()
                // G-4 健康数据分享：查看端点凭令牌访问、**必须免登录**（对方无账号）。
                // 只放行 GET /view；创建/列表/撤销仍走 authenticated。
                // 令牌只存 SHA-256 哈希、限期 + 可撤销（见 ShareService）。
                .antMatchers(HttpMethod.GET, "/api/share/view").permitAll()
                .antMatchers("/api/food/search").permitAll()
                .antMatchers("/api/food/list").permitAll()
                .antMatchers(HttpMethod.GET, "/api/food/catalog", "/api/food/catalog/**").permitAll()
                // 本地磁盘静态资源（WebConfig 把 /uploads/** 映射到 upload.path）：
                // 浏览器 <img> 标签无法携带 Authorization 头，不放行则同源部署下
                // 头像/分享页图片全部 401 裂图。目录内只有 UUID 命名的
                // jpg/jpeg/png/webp（FileService 生成），无可执行内容，放行安全。
                .antMatchers("/uploads/**").permitAll()
                .antMatchers(HttpMethod.GET, "/api/recipes", "/api/recipes/**").permitAll()
                .antMatchers("/api/recipes", "/api/recipes/**").authenticated()
                .antMatchers(HttpMethod.GET, "/api/articles", "/api/articles/**").permitAll()
                .antMatchers("/api/articles", "/api/articles/**").authenticated()
                .anyRequest().authenticated()
            .and()
            // 注意：RateLimitFilter 为 @Component，由 Spring Boot 自动注册到 servlet 层
            // （先于本安全链执行，对所有请求生效，见 shouldNotFilter 只拦 /api/auth/ 与 /api/ai/）
            .addFilterBefore(jwtFilter, UsernamePasswordAuthenticationFilter.class);

        return http.build();
    }

    @Bean
    public CorsConfigurationSource corsConfigurationSource() {
        CorsConfiguration configuration = new CorsConfiguration();
        configuration.setAllowedOriginPatterns(Arrays.asList("http://localhost:*", "http://127.0.0.1:*"));
        configuration.setAllowedMethods(Arrays.asList("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"));
        configuration.setAllowedHeaders(Arrays.asList("*"));
        configuration.setAllowCredentials(true);
        UrlBasedCorsConfigurationSource source = new UrlBasedCorsConfigurationSource();
        source.registerCorsConfiguration("/**", configuration);
        return source;
    }

    @Bean
    public PasswordEncoder passwordEncoder() {
        return new BCryptPasswordEncoder();
    }
}
