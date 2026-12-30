#!/usr/bin/env bash
# Run as the data host's unprivileged user. Never change V1, firewall or TLS settings.
set -Eeuo pipefail
umask 077
src=$(cd "$(dirname "$0")/.." && pwd -P)
base="$HOME/btc-pattern-v2"
units="$HOME/.config/systemd/user"
export BTC_DATA_DIR="$base/runtime"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
python_bin=${PYTHON:-python3}
fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $EUID != 0 ]] || fail '请使用非 root 用户执行，勿加 sudo'
case ${1:-install} in
  install|rollback) ;;
  verify) exec "$python_bin" "$base/current/scripts/verify.py" "${@:2}" ;;
  *) fail '用法：bash scripts/deploy.sh [install|rollback|verify [URL]]' ;;
esac
systemctl --user show-environment >/dev/null || fail '当前 SSH 会话缺少用户级 systemd'
if [[ -e "$base" ]]; then
  [[ -f "$base/.btc-managed" && ! -L "$base" ]] || fail '已有同名目录，未覆盖'
else
  [[ ${1:-install} != rollback ]] || fail '尚未安装'
  mkdir -m 700 "$base"
  touch "$base/.btc-managed"
fi
exec 9>"$base/.lock"
flock -n 9 || fail '已有部署任务'
mkdir -p "$base/releases" "$units"
files=(btc-v2.service btc-v2-collector.service btc-v2-backup.service btc-v2-backup.timer btc-v2-backfill.service btc-v2-backfill.timer)
for file in "${files[@]}"; do
  if [[ -e "$units/$file" || -L "$units/$file" ]]; then
    [[ ! -L "$units/$file" && -f "$units/$file" && $(head -1 "$units/$file") == '# Managed by btc-pattern-v2/scripts/deploy.sh' ]] || fail "同名服务已存在：$file"
  fi
done
old=$(readlink "$base/current" || true)
if [[ -z "$old" ]]; then
  "$python_bin" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",18742))' || fail '18742 端口不可用'
fi
if [[ ${1:-install} == rollback ]]; then
  release=$(readlink "$base/previous" || true)
  [[ "$release" == "$base"/releases/* && -f "$release/web/dist/index.html" && -f "$release/REVISION" && -f "$release/scripts/verify.py" ]] || fail '没有可回退的版本'
else
  "$python_bin" -c 'import sys; assert sys.version_info >= (3,10), "Python >= 3.10 required"'
  release=$(mktemp -d "$base/releases/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
  mkdir -p "$release/web" "$release/scripts"
  cd "$src"
  if [[ -e .git ]]; then
    [[ -z $(git status --porcelain --untracked-files=normal) ]] || fail '请从干净的 Git 发布目录执行'
    revision=$(git rev-parse --verify HEAD)
  else
    revision=$(cat REVISION)
  fi
  [[ $revision =~ ^[0-9a-f]{40}$ ]] || fail '缺少有效的发布提交 SHA'
  printf '%s\n' "$revision" > "$release/REVISION"
  snapshot=${BTC_SNAPSHOT:-"$src/snapshot.npz"}
  if [[ -z ${BTC_SNAPSHOT:-} && ! -f "$snapshot" && -n "$old" ]]; then
    snapshot="$old/snapshot.npz"
  fi
  [[ -s "$snapshot" ]] || fail '缺少独立行情快照，请设置 BTC_SNAPSHOT 或按 DATA.md 生成'
  cp "$snapshot" "$release/snapshot.npz"
  cp requirements.txt data.py ingest.py preview.py engine.py validation.py scanner.py comparisons.py research_pages.py server.py snapshot.py "$release/"
  cp scripts/verify.py scripts/audit_history.py "$release/scripts/"
  cp -R deploy "$release/"
  if [[ ! -e .git && -s web/dist/index.html && ${REBUILD_WEB:-0} != 1 ]]; then
    cp -R web/dist "$release/web/"
  else
    cp -R web/{src,index.html,package.json,package-lock.json,tsconfig.json,vite.config.ts} "$release/web/"
    (cd "$release/web" && npm ci --no-audit --no-fund && npm run build)
  fi
  test -s "$release/web/dist/index.html"
  "$python_bin" -m venv "$release/.venv"
  py="$release/.venv/bin/python"
  "$py" -m pip install --only-binary=:all: -r "$release/requirements.txt"
  backup="$base/pre-deploy/${release##*/}"
  source_db=${V1_SOURCE:-$HOME/btc-pattern/btc.sqlite3}
  args=(--backup "$backup")
  if [[ -n ${BTC_MINUTES:-} ]]; then
    args+=(--minutes "$(realpath -e "$BTC_MINUTES")")
  fi
  if [[ -e "$source_db" || -n ${V1_SOURCE:-} ]]; then
    args+=(--legacy "$(realpath -e "$source_db")")
  else
    printf '%s\n' '未发现默认路径的 V1 库。若在其他目录，请用 V1_SOURCE 指定。'
  fi
  (cd "$release" && "$py" -c 'import server' && "$py" snapshot.py "${args[@]}" && "$py" ingest.py bootstrap)
  printf '升级前的行情备份 %s\n' "$backup"
fi
activate() {
  local target=$1
  ln -s "$target" "$base/.next-$$" || return 1
  mv -Tf "$base/.next-$$" "$base/current" || return 1
  for file in "${files[@]}"; do
    install -m 600 "$target/deploy/$file" "$units/.$file-$$" || return 1
    mv -Tf "$units/.$file-$$" "$units/$file" || return 1
  done
  systemctl --user daemon-reload || return 1
  systemctl --user enable btc-v2.service btc-v2-collector.service btc-v2-backup.timer || return 1
  systemctl --user restart btc-v2.service || return 1
  for _ in {1..40}; do
    if curl --noproxy '*' -fs --max-time 3 http://127.0.0.1:18742/api/v2/data-status |
       "$python_bin" "$target/scripts/verify.py" --health 2>/dev/null &&
       curl --noproxy '*' -fs --max-time 3 http://127.0.0.1:18742/ | grep -F 'id="app"' >/dev/null; then
      systemctl --user restart btc-v2-collector.service btc-v2-backup.timer || return 1
      return 0
    fi
    sleep 1
  done
  return 1
}
# An interrupted import resumes from its catalog checkpoints.
running_before=0
if [[ -n "$old" ]]; then
  systemctl --user is-active --quiet btc-v2-backfill.timer && running_before=1
  systemctl --user stop btc-v2-backfill.timer btc-v2-backfill.service btc-v2-backup.service
fi
if ! activate "$release"; then
  if [[ -n "$old" ]]; then
    activate "$old" || fail '升级和恢复均失败，请检查用户服务日志。V1 未变更。'
    if [[ "$running_before" = 1 ]]; then systemctl --user start btc-v2-backfill.timer; fi
    fail '新版健康检查失败，已切回旧版本。'
  fi
  fail '启动失败，请检查 journalctl --user -u btc-v2.service。V1 未变更。'
fi
if [[ -n "$old" ]]; then ln -sfnT "$old" "$base/previous"; fi
if [[ ${1:-install} != rollback && ${BTC_BACKFILL:-1} == 1 ]]; then
  systemctl --user enable --now btc-v2-backfill.timer
else
  systemctl --user disable --now btc-v2-backfill.timer
fi
printf '%s\n' "新版已启动 $release" "提交 $(cat "$release/REVISION")" "本机访问 http://127.0.0.1:18742/ ，反代步骤见 DEPLOY.md"
loginctl show-user "$(id -un)" -p Linger || true
