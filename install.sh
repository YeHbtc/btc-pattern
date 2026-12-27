#!/bin/sh
set -eu
umask 077
cd "$(dirname "$0")"
base="$HOME/btc-pattern"
units="$HOME/.config/systemd/user"
test -x /usr/bin/python3
/usr/bin/python3 -c 'import sqlite3,sys; assert sys.version_info >= (3,9)'
systemctl --user show-environment >/dev/null
if [ -e "$base" ]; then echo "已存在 $base，请先核实原部署，未覆盖。"; exit 1; fi
for u in btc-pattern.service btc-pattern-refresh.service btc-pattern-refresh.timer; do
  if [ -e "$units/$u" ]; then echo "已有同名服务 $u，未覆盖。"; exit 1; fi
done
/usr/bin/python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",18741))'
mkdir -m 700 "$base"
cp BTC.html fetch.py refresh.py btc.sqlite3 "$base/"
(cd "$base" && /usr/bin/python3 refresh.py --offline && test -s public/index.html)
mkdir -p "$units"
cp btc-pattern.service btc-pattern-refresh.service btc-pattern-refresh.timer "$units/"
systemctl --user daemon-reload
systemctl --user enable --now btc-pattern.service btc-pattern-refresh.timer
sleep 2
systemctl --user is-active btc-pattern.service btc-pattern-refresh.timer
/usr/bin/python3 -c 'from urllib.request import urlopen; assert b"BTCUSDT" in urlopen("http://127.0.0.1:18741/", timeout=5).read()'
loginctl show-user "$(id -un)" -p Linger || true
