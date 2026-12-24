# 외부 참고 및 제약 (확인일 2026-12-19)

- LangCore https://github.com/Misakago/langcore-live2d-studio (코드 AGPL-3.0; 에셋별 별도 라이선스, 원본 README/라이선스 검증 필수).
- OpenAI-compatible HTTP API (`/v1/models`, `/v1/chat/completions` SSE 스트리밍; 모델 ID는 고정하지 않고 활성 엔드포인트에서 조회·검증, 프론트엔드 직통 호출 금지).
- Cloudflare Access JWT 검증 https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/ ; Tunnel 설정 https://developers.cloudflare.com/tunnel/reference/origin-parameters/
- OIDC Core https://openid.net/specs/openid-connect-core-1_0.html ; OAuth PKCE https://www.rfc-editor.org/rfc/rfc7636 (구현 시 공식 규격·지원 라이브러리 최신 보안 정책 확인).
