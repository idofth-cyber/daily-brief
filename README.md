# 프로본부 모닝 브리프

- 홈페이지: https://idofth-cyber.github.io/daily-brief/
- 관리자: https://idofth-cyber.github.io/daily-brief/admin.html

| 파일 | 역할 |
|---|---|
| `scripts/build_brief.py` | 구글뉴스 RSS 수집 → 같은 소식 묶기·순위 → ECOS/FRED 지표 → `docs/data/날짜.json` |
| `scripts/render_brief.py` | JSON → HTML (홈페이지·메일 공용, `docs/brief/날짜.html`) |
| `scripts/send_mail.py` | 네이버 SMTP 발송 (수신자는 숨은참조) |
| `config/queries.json` | 키워드·검색어·필터·지표·발송 설정 (관리자 페이지에서 수정) |
| `config/recipients.enc` | 암호화된 수신자 목록 |
| `docs/vault.json` | 관리자 비밀번호로 암호화한 GitHub 토큰 (잠금 화면이 읽음) |
| `.github/workflows/brief.yml` | 매일 06:30 KST 실행 + 수동 실행(날짜·발송 방식) |

Secrets: `ECOS_API_KEY`, `FRED_API_KEY`, `SMTP_USER`, `SMTP_PASSWORD`, `RECIPIENTS_KEY`(관리자 최초 설정 때 자동 등록)
