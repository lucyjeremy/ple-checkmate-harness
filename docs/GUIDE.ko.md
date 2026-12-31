# 제출까지 할 일 (한국어 안내)

마감은 **2027년 1월 5일 23:59 UTC, 한국 시각 1월 6일 오전 8:59**입니다.

## 1. 본인만 할 수 있는 준비

1. **대회 참가**: [대회 페이지](https://www.kaggle.com/competitions/physical-engineerings-last-exam)에서 Join Hackathon을 누르고 규칙에 동의합니다. 만 18세 이상이어야 합니다.
2. **데이터 접근**: [Hugging Face 데이터셋](https://huggingface.co/datasets/google/physical-engineerings-last-exam) 약관에 동의하면 바로 승인됩니다. 그다음 [읽기 토큰](https://huggingface.co/settings/tokens)을 만듭니다.
3. **모델 접근**: Anthropic API 키나 결제가 연결된 Google Cloud 프로젝트가 필요합니다. 데이터 학습·공유 설정은 꺼야 합니다.
4. **실행 환경**: Docker가 되는 리눅스가 필요합니다. 앱 이미지를 쓰는 12개 과제까지 돌리려면 CPU 8개, 메모리 32GB, 디스크 150GB 정도의 VM이 안전합니다. 메모리 16GB PC에서는 가벼운 17개 과제(`light`)만 권합니다.

## 2. 설치 (리눅스 또는 WSL 2의 홈 폴더)

```bash
git clone https://github.com/google-research/ple.git ple-kit
git clone https://github.com/lucyjeremy/ple-checkmate-harness.git
uv tool install harbor==0.20.0 --with websockets
```

`ple-kit/local.env` 파일을 직접 만들어 키를 넣습니다. 이 파일은 깃에 올라가지 않습니다.

```
HF_TOKEN=...
ANTHROPIC_API_KEY=...
```

## 3. 실행

제출 모델과 같은 Opus 5.6으로 과제 1개만 먼저 돌려 비용을 확인합니다. 이 과제는 코드로 채점해서 채점 비용이 따로 들지 않습니다.

```bash
cd ple-checkmate-harness
scripts/dev.sh opus-1 anthropic/claude-opus-5-6 wind-diaphragm-shear
```

실제 청구액은 [Console 비용 페이지](https://platform.claude.com/spending/cost)에서 확인합니다. 남은 크레딧을 보고 과제를 하나씩 늘립니다. 크레딧이 모자라면 Writeup의 비교 실험은 더 싼 모델로 돌립니다.

```bash
scripts/dev.sh opus-2 anthropic/claude-opus-5-6 lv-cable-sizing
scripts/dev.sh haiku anthropic/claude-haiku-5-5 wind-diaphragm-shear,lv-cable-sizing CACHE_TTL=5m
```

## 4. 결과 정리와 제출

```bash
(cd ../ple-kit && uv run python -m kit artifacts ../ple-checkmate-harness --from runs/opus-1)
uv run --with-requirements requirements.txt python scripts/analyse_runs.py opus=../ple-kit/runs/opus-1 haiku=../ple-kit/runs/haiku
```

1. `docs/WRITEUP.md`의 `[[...]]`를 `docs/results.md`의 실제 숫자로 채웁니다.
2. 커밋하고 푸시한 뒤 `git rev-parse HEAD` 값을 Writeup 맨 위에 적습니다.
3. 캐글 Writeups 탭에서 New Writeup을 눌러 붙여 넣고, 그림 3개와 표지 이미지, 레포 링크를 넣어 제출합니다.

공개 레포이므로 `artifacts/`에 개인정보나 키가 없는지 푸시 전에 확인하세요.
