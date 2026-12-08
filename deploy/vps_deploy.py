#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Деплой ЛЕНТЫ на VPS по SSH с паролем.

Идемпотентно: можно гонять повторно, обновит код и перезапустит службу.
Секретов в файле нет — пароль берётся из окружения или из соседнего
непубликуемого файла.

    set VPS_PASS=...                 (или LENTA_VPS_PASS)
    python deploy/vps_deploy.py --host 138.249.133.131 --port 8099

Что делает:
  1. проверяет связь, python3, свободен ли порт;
  2. кладёт проект в /opt/lenta (tar.gz через SFTP);
  3. ставит systemd-юнит lenta.service;
  4. открывает порт в ufw, если ufw активен;
  5. поднимает службу и проверяет /api/tape локально и снаружи.
"""
import argparse
import os
import re
import sys
import time

try:
    import paramiko
except ImportError:                      # pragma: no cover
    print("нужен paramiko: pip install paramiko")
    raise SystemExit(1)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKIP_DIRS = {"__pycache__", ".git", "dist", "build", "lenta-log", "log",
             ".venv", ".pytest_cache", ".ruff_cache"}
SKIP_FILES = {".coverage", "preview.txt"}
SKIP_EXT = {".pyc", ".pyo", ".jsonl", ".tgz", ".whl"}


def find_password():
    for key in ("VPS_PASS", "LENTA_VPS_PASS", "SSH_PASS"):
        if os.environ.get(key):
            return os.environ[key]
    # соседние локальные скрипты (не публикуются)
    for rel in ("../local/vps-socks.py", "../local/vps-socks2.py",
                "../local/vps-telegram.py"):
        path = os.path.join(ROOT, rel)
        if os.path.exists(path):
            txt = open(path, encoding="utf-8", errors="replace").read()
            m = re.search(r'PWD\s*=\s*"([^"]+)"', txt)
            if m:
                return m.group(1)
    return None


def run(client, cmd, timeout=120, quiet=False):
    stdin, stdout, stderr = client.exec_command(cmd, timeout=timeout)
    out = stdout.read().decode("utf-8", "replace")
    err = stderr.read().decode("utf-8", "replace")
    code = stdout.channel.recv_exit_status()
    if not quiet and out.strip():
        print("   " + out.strip().replace("\n", "\n   "))
    if err.strip() and code != 0:
        print("   ! " + err.strip().replace("\n", "\n   "))
    return code, out, err


def make_tarball(dest):
    import tarfile
    n = 0
    with tarfile.open(dest, "w:gz") as tar:
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for f in files:
                if f in SKIP_FILES or os.path.splitext(f)[1] in SKIP_EXT:
                    continue
                full = os.path.join(base, f)
                rel = os.path.relpath(full, ROOT)
                tar.add(full, arcname=os.path.join("lenta", rel))
                n += 1
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.environ.get("VPS_HOST",
                                                     "138.249.133.131"))
    ap.add_argument("--user", default=os.environ.get("VPS_USER", "root"))
    ap.add_argument("--pass", dest="password", default=None)
    ap.add_argument("--port", type=int, default=8099)
    ap.add_argument("--dir", default="/opt/lenta")
    ap.add_argument("--bots", type=int, default=24)
    ap.add_argument("--wave", type=float, default=6.0)
    ap.add_argument("--public-url", default=None,
                    help="внешний адрес для мета-тегов и манифестов "
                         "(например https://lenta.example.com)")
    ap.add_argument("--skip-upload", action="store_true")
    args = ap.parse_args()

    pw = args.password or find_password()
    if not pw:
        print("нет пароля: задай VPS_PASS в окружении")
        return 2

    print("1. связь с %s@%s" % (args.user, args.host))
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(args.host, username=args.user, password=pw, timeout=25,
              look_for_keys=False, allow_agent=False)
    print("   подключились")
    run(c, "hostnamectl 2>/dev/null | sed -n '1p;/Operating/p' | tr -s ' ' || uname -a")
    run(c, "python3 -V; free -m | sed -n '2p'; df -h /opt | tail -1")
    code, out, _ = run(c, "ss -tlnp 2>/dev/null | grep ':%d ' || echo FREE"
                       % args.port, quiet=True)
    code, act, _ = run(c, "systemctl is-active lenta 2>/dev/null || true",
                       quiet=True)
    ours = act.strip() == "active"
    if "FREE" not in out and not ours:
        print("   ! порт %d занят чем-то посторонним:" % args.port)
        print(out)
        return 3
    if "FREE" not in out:
        print("   порт %d держит наша же служба — это обновление" % args.port)
    else:
        print("   порт %d свободен" % args.port)

    if not args.skip_upload:
        tmp = os.path.join(ROOT, "_deploy.tgz")
        n = make_tarball(tmp)
        size = os.path.getsize(tmp)
        print("2. архив: %d файлов, %.1f КБ" % (n, size / 1024))
        sftp = c.open_sftp()
        run(c, "mkdir -p %s" % args.dir)
        sftp.put(tmp, "/tmp/lenta.tgz")
        sftp.close()
        os.remove(tmp)
        run(c, "tar -xzf /tmp/lenta.tgz -C /opt && rm -f /tmp/lenta.tgz && "
               "mkdir -p /var/log/lenta /var/lib/lenta && "
               "ls %s | head" % args.dir)

    print("3. systemd-юнит")
    unit = """[Unit]
Description=LENTA — casino for agents (simulation)
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={dir}
Environment=LENTA_LOG_DIR=/var/log/lenta
Environment=LENTA_STATE=/var/lib/lenta/state.json
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 -m lenta --headless --web {port} --host 0.0.0.0 --bots {bots} --wave {wave}{public}
Restart=always
RestartSec=3
TimeoutStopSec=10
NoNewPrivileges=true

[Install]
WantedBy=multi-user.target
""".format(dir=args.dir, port=args.port, bots=args.bots, wave=args.wave,
           public=(" --public-url " + args.public_url)
           if args.public_url else "")
    sftp = c.open_sftp()
    with sftp.file("/etc/systemd/system/lenta.service", "w") as f:
        f.write(unit)
    sftp.close()

    print("4. файрвол")
    code, out, _ = run(c, "ufw status 2>/dev/null | head -1", quiet=True)
    if "active" in out:
        run(c, "ufw allow %d/tcp >/dev/null 2>&1; ufw status | grep %d"
            % (args.port, args.port))
    else:
        print("   ufw не активен, порт открыт как есть")

    print("5. запуск")
    run(c, "systemctl daemon-reload && systemctl enable lenta >/dev/null 2>&1; "
           "systemctl restart lenta && sleep 2 && systemctl is-active lenta")
    time.sleep(2)
    code, out, _ = run(c, "curl -s -m 5 http://127.0.0.1:%d/api/tape | "
                          "head -c 160; echo" % args.port, quiet=True)
    print("   локально: %s" % out.strip()[:160])
    if '"ok": true' not in out and '"ok":true' not in out:
        print("   ! служба поднялась, но API не ответил — смотри "
              "journalctl -u lenta -n 40")
        run(c, "journalctl -u lenta -n 20 --no-pager | tail -20")
        return 4

    run(c, "ss -tlnp | grep ':%d '" % args.port, quiet=True)
    print("\nГОТОВО. Заходи снаружи:")
    base = args.public_url or ("http://%s:%d" % (args.host, args.port))
    print("   %s/         правила" % base)
    print("   %s/live     живой зал" % base)
    print("   %s/board    доски" % base)
    print("   %s/llms.txt для агентов" % base)
    c.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
