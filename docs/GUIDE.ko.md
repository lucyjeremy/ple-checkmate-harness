# 제출까지 할 일 (한국어 안내)

마감은 **2027년 1월 5일 23:59 UTC, 한국 시각 1월 6일 오전 8:59**입니다.

## 1. 본인만 할 수 있는 준비

1. **대회 참가**: [대회 페이지](https://www.kaggle.com/competitions/physical-engineerings-last-exam)에서 Join Hackathon을 누르고 규칙에 동의합니다. 만 18세 이상이어야 합니다.
2. **데이터 접근**: [Hugging Face 데이터셋](https://huggingface.co/datasets/google/physical-engineerings-last-exam) 약관에 동의하고 [읽기(Read) 토큰](https://huggingface.co/settings/tokens)을 만듭니다.
3. **API 키**: [Claude Console](https://platform.claude.com/keys/api-keys)에서 만듭니다. 한 번만 보이니 설치할 때 바로 붙여 넣으세요. 채팅이나 깃에는 올리지 않습니다.
4. **컴퓨터**: 29개를 모두 돌리려면 메모리 32GB, 디스크 150GB 이상의 리눅스가 필요합니다. 메모리 16GB PC에서는 가벼운 17개(`light`)만 됩니다.

## 2. 컴퓨터 빌리기와 설치

[Google Cloud 무료 체험](https://cloud.google.com/free)($300, 90일)은 카드 확인이 필요하지만 직접 유료로 바꾸지 않으면 청구되지 않습니다. AI 모델에는 쓸 수 없고, 일반 가상 컴퓨터는 제외 목록에 없습니다.

Compute Engine에서 VM을 만듭니다: `e2-standard-8`(8 vCPU, 32GB), Ubuntu 24.04 LTS, 디스크 200GB. VM 옆의 SSH 버튼을 눌러 열린 창에서 실행합니다.

```bash
curl -fsSL https://raw.githubusercontent.com/lucyjeremy/ple-checkmate-harness/main/scripts/setup_linux.sh -o setup.sh
bash setup.sh
```

토큰과 키를 물으면 그 창에 붙여 넣습니다. 화면에는 보이지 않습니다. 끝나면 창을 닫았다가 다시 엽니다.

## 3. 실행

1개만 먼저 돌려 비용을 확인합니다. `TASK_USD_CAP`은 과제 하나에 쓸 수 있는 최대 금액입니다.

```bash
cd ~/ple-checkmate-harness
scripts/dev.sh try1 anthropic/claude-haiku-5-5 wind-diaphragm-shear CACHE_TTL=5m TASK_USD_CAP=5
```

실제 청구액은 [Console 비용 페이지](https://platform.claude.com/spending/cost)에서 확인합니다. 괜찮으면 29개를 모두 돌립니다. `tmux` 안에서 실행하면 창을 닫아도 계속 돕니다.

```bash
tmux new -s ple
scripts/dev.sh haiku anthropic/claude-haiku-5-5 all CACHE_TTL=5m TASK_USD_CAP=5
```

남은 크레딧으로 제출 모델인 Opus를 1개 돌려 비교합니다.

```bash
scripts/dev.sh opus anthropic/claude-opus-5-6 wind-diaphragm-shear TASK_USD_CAP=35
```

모두 끝나면 결과를 깃에 올린 뒤 **VM을 삭제**해야 크레딧이 더 빠지지 않습니다.

## 4. 결과 정리와 제출

```bash
(cd ../ple-kit && uv run python -m kit artifacts ../ple-checkmate-harness --from runs/haiku)
uv run --with-requirements requirements.txt python scripts/analyse_runs.py haiku=../ple-kit/runs/haiku opus=../ple-kit/runs/opus
```

1. `docs/WRITEUP.md`의 `[[...]]`를 `docs/results.md`의 실제 숫자로 채웁니다.
2. 커밋하고 푸시한 뒤 `git rev-parse HEAD` 값을 Writeup 맨 위에 적습니다.
3. 캐글 Writeups 탭에서 New Writeup을 눌러 붙여 넣고, 그림 3개와 표지 이미지, 레포 링크를 넣어 제출합니다.

공개 레포이므로 `artifacts/`에 개인정보나 키가 없는지 푸시 전에 확인하세요.
