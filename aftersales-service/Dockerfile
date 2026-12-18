# 多阶段构建：Stage 1 编译打包，Stage 2 精简 JRE 运行
FROM maven:3.9-eclipse-temurin-17 AS builder
WORKDIR /build
COPY pom.xml .
COPY src ./src
RUN mvn -B -q -DskipTests package

FROM eclipse-temurin:17-jre-alpine
WORKDIR /app
COPY --from=builder /build/target/aftersales-service-*.jar /app/app.jar
EXPOSE 8081
ENV SERVER_ADDRESS=0.0.0.0
ENTRYPOINT ["java", "-Dfile.encoding=UTF-8", "-jar", "/app/app.jar"]
