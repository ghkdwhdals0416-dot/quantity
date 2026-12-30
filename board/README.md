# 수정 관리판
물량산출 앱의 수정사항, 시험, 동의, 적용을 관리하는 사이트입니다. 물량 계산과는 관계없습니다.

- `app.py`: 화면
- `store.py`: 기록 저장(비공개 저장소의 `board.json`), PR 읽기와 합치기, 적용 조건
- `guide.md`: 팀원 가이드 내용

## Streamlit Secrets
실제 값은 Streamlit의 Secrets 칸에만 넣습니다. **저장소에 올리지 않습니다.**
```toml
password = "팀 비밀번호 (10자 이상)"
github_token = "GitHub 토큰"
data_repo = "ghkdwhdals0416-dot/quantity-board-data"
app_repo = "ghkdwhdals0416-dot/quantity"
```
토큰은 GitHub의 Fine-grained token으로 만들고, 위 두 저장소만 고른 뒤 Contents는 Read and write, Pull requests는 Read-only로 줍니다.
