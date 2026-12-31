#!/usr/bin/env bash
# Runs dev tasks on a copy of this entry, so that a local model or an ablation
# never touches submission.yaml.
#
#   scripts/dev.sh LABEL MODEL_API TASKS [KEY=VALUE ...]
#
#   scripts/dev.sh full      anthropic/claude-opus-5-6 wind-diaphragm-shear,lv-cable-sizing
#   scripts/dev.sh no-review anthropic/claude-opus-5-6 wind-diaphragm-shear,lv-cable-sizing MAX_REVIEW_ROUNDS=0
#
# TASKS may be `all`, `light` (the 17 tasks without the 17 GB application images) or
# `heavy` (the other 12, up to 16 GB of memory each). TRIALS=n runs n at a time.
# KEY=VALUE pairs become harness settings (ple/config.py).
# PLE_KIT is the google-research/ple clone (default ../ple-kit); keys come from
# $PLE_KIT/local.env. Results go to $PLE_KIT/runs/LABEL. To put a run's outputs
# into this entry afterwards:
#
#   (cd "$PLE_KIT" && uv run python -m kit artifacts "$ENTRY" --from runs/LABEL)
set -euo pipefail
export PATH="$HOME/.local/bin:$PATH" # uv and harbor
[ $# -ge 3 ] || { sed -n '2,20p' "$0"; exit 2; }
label=$1 model=$2 tasks=$3
shift 3
entry=$(cd "$(dirname "$0")/.." && pwd)
kit=$(cd "${PLE_KIT:-$entry/../ple-kit}" && pwd)
light=data-hall-mep-routing,fire-test-validation-memo,data-hall-mep-routing-offset,eor-review-corrections
light+=,foundation-strategy,landscape-sheet-revision,data-center-site-model,frame-extension-method
light+=,mv-conveyance-study,data-hall-device-takeoff,division-26-specifications,heat-rejection-life-cycle-cost
light+=,cooling-water-flush-plan,wind-diaphragm-shear,seismic-diaphragm-shear,roof-deck-design,lv-cable-sizing
heavy=engineers-estimate-check,footing-settlement-verification,solar-supplemental-review,solar-witness-test-package
heavy+=,fire-solve-convergence,les-mesh-resolution,fill-compaction-acceptance,shoring-design-verification
heavy+=,emergency-spillway-check,pre-application-capacity-response,permission-to-operate-memo,backfeed-energization-reply
[ "$tasks" = light ] && tasks=$light
[ "$tasks" = heavy ] && tasks=$heavy

copy=$(mktemp -d)/checkmate-engineer
trap 'rm -rf "$(dirname "$copy")"' EXIT
git -C "$entry" ls-files -z --cached --others --exclude-standard | grep -zv '^artifacts/' |
  (cd "$entry" && tar --null -T - -cf -) | (mkdir -p "$copy" && tar -xf - -C "$copy")
sed -i "s|^model_api: .*|model_api: $model|" "$copy/submission.yaml"
for pair in "$@"; do # `env:` is the last key of the file
  printf '  %s: "%s"\n' "${pair%%=*}" "${pair#*=}" >>"$copy/submission.yaml"
done
git -C "$copy" init -q
git -C "$copy" add -A
git -C "$copy" -c user.name=dev -c user.email=dev@example.invalid commit -qm "$label"
sed -n '/^name/,$p' "$copy/submission.yaml"

args=("$copy" --out "$kit/runs/$label" --no-export --trials "${TRIALS:-1}")
[ -f "$kit/local.env" ] && args+=(--env-file "$kit/local.env")
[ "$tasks" = all ] || args+=(--tasks "$tasks")
cd "$kit"
uv run python eval/run.py "${args[@]}"
