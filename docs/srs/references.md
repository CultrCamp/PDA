# 외부 참고 및 제약 (확인일 2026-12-19, 인증 표준 2026-12-26 추가 확인)

- LangCore https://github.com/Misakago/langcore-live2d-studio (코드 AGPL-3.0; 에셋별 별도 라이선스, 원본 README/라이선스 검증 필수).
- OpenAI-compatible HTTP API (`/v1/models`, `/v1/chat/completions` SSE 스트리밍; 모델 ID는 고정하지 않고 활성 엔드포인트에서 조회·검증, 프론트엔드 직통 호출 금지).
- Cloudflare Access JWT 검증 https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/authorization-cookie/validating-json/ ; Tunnel 설정 https://developers.cloudflare.com/tunnel/reference/origin-parameters/
- OIDC Core https://openid.net/specs/openid-connect-core-1_0.html ; OAuth PKCE https://www.rfc-editor.org/rfc/rfc7636 (구현 시 공식 규격·지원 라이브러리 최신 보안 정책 확인).
- WebAuthn Level 3 (W3C Recommendation, 2026-08-25) https://www.w3.org/TR/webauthn-3/ ; Level 2 (2021-04-08) https://www.w3.org/TR/webauthn-2/ ; FIDO synced passkey guidance https://fidoalliance.org/wp-content/uploads/2024/05/Synced-Passkey-Deployment_-_Emerging-Practices-for-Consumer-Use-Cases_2024-Final.pdf
- OWASP Session Management https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html ; Authentication https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html ; Passkey Security https://cheatsheetseries.owasp.org/cheatsheets/Passkey_Security_Cheat_Sheet.html
- NIST SP 800-63B-4 (2025-07) https://pages.nist.gov/800-63-4/sp800-63b.html ; RFC 9700 (BCP 240, 2025-01) https://www.rfc-editor.org/rfc/rfc9700 ; RFC 9449 (DPoP, 2023-09) https://www.rfc-editor.org/rfc/rfc9449
- W3C Device Bound Session Credentials (First Public Working Draft, 2025-08-21) https://www.w3.org/TR/dbsc/ ; Editor's Draft https://w3c.github.io/webappsec-dbsc/ ; W3C Web Cryptography API https://www.w3.org/TR/WebCryptoAPI/ (확인일 2026-12-26)
