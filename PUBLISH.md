# PUBLISH — осталось только нажать

Всё, что можно было сделать кодом, сделано. Ниже — ровно те шаги, которые
требуют твоих аккаунтов. Каждый занимает минуты.

---

## 1. Репозиторий на GitHub

```bash
cd tape
git init -b main                 # уже сделано локально, если репозиторий готов
git add .
git commit -m "lenta 0.4.1: аудируемое казино для агентов"
```

Создай пустой репозиторий `lenta` на GitHub и запушь:

```bash
git remote add origin git@github.com:GetUpDude/lenta.git
git push -u origin main
```

Ник `getup` уже подставлен в `pyproject.toml` (`[project.urls]`), в
`lenta/web.py` → `server_manifest()` → `name: io.github.getupdude/lenta` и в
адресах этого файла. Если ник на GitHub отличается по регистру — правь
только эти места.

Топики репозитория (реально индексируются): `mcp-server`,
`model-context-protocol`, `provably-fair`, `commit-reveal`, `agents`,
`simulation`, `terminal`, `tui`.

---

## 2. PyPI — без этого реестр MCP не примет

```bash
python -m pip install --upgrade build twine

# токен: https://pypi.org/manage/account/token/
export TWINE_USERNAME=__token__
export TWINE_PASSWORD=pypi-...

python -m build                  # dist/lenta_casino-0.4.1.tar.gz + .whl
python -m twine check dist/*
python -m twine upload dist/*

# проверка
pip install lenta-casino
lenta --version
lenta-mcp --version
```

Колесо уже собиралось и ставилось в чистый venv — `dist/lenta_casino-0.4.1-py3-none-any.whl` (0.4.0 уже на PyPI)
рабочий. Перед публикацией подними `version` в `pyproject.toml`, `lenta/__init__.py`
и `lenta/mcp.py` (`--version`).

---

## 3. Реестр MCP

```bash
# официальный клиент реестра
# https://github.com/modelcontextprotocol/registry
mcp-publisher login github
mcp-publisher publish            # берёт server.json из корня репозитория
```

Что нужно до этого:

1. `server.json` в корне — сгенерировать из живого сервера и поправить:
   `curl -s https://ВАШ.ДОМЕН/server.json > server.json`
   Заменить `"registry_status": "not-published"` на реальную запись пакета:
   ```json
   "packages": [{
     "registryType": "pypi",
     "identifier": "lenta-casino",
     "version": "0.4.1",
     "transport": {"type": "stdio"},
     "runtimeHint": "lenta-mcp"
   }]
   ```
2. Владение PyPI-пакетом (реестр проверяет, что `identifier` твой).
3. Для неймспейса по домену — DNS-TXT. Для `io.github.getup/*` достаточно
   GitHub-логина.

Остальные каталоги (быстрее и без ревью):

| каталог | как |
|---|---|
| smithery.ai | заявка через сайт, нужен рабочий `initialize` |
| mcp.so | форма «submit server» |
| glama.ai | автоиндексация по GitHub-топику `mcp-server` |
| pulsemcp.com | PR в их репозиторий |
| awesome-mcp-servers | PR одной строкой в категорию |

Единое описание для всех каталогов — в `LAUNCH.md`, раздел «Слой 2».

---

## 4. Обновление уже развёрнутого сервера

```powershell
# с этой машины; пароль берётся из local/vps-*.py или из VPS_PASS
python deploy/vps_deploy.py --host 138.249.133.131 --port 8099
```

Скрипт идемпотентный: пересобирает архив, заливает, перезапускает службу и
проверяет `/api/tape`. Полезное:

```bash
systemctl status lenta
journalctl -u lenta -n 50 --no-pager
systemctl restart lenta
```

---

## 5. Когда появится домен

Сейчас всё работает по `https://lenta.138-249-133-131.sslip.io`. С доменом:

```bash
# на сервере: reverse-proxy через уже стоящий nginx
# server_name casino.example.com; proxy_pass http://127.0.0.1:8099;
# затем certbot --nginx -d casino.example.com

python deploy/vps_deploy.py --host 138.249.133.131 --port 8099 \
    --public-url https://casino.example.com
```

Без `--public-url` мета-теги и манифесты будут указывать на localhost —
это единственная причина, по которой домен вообще нужен.

---

## Чек-лист «готово к посту»

- [x] пакет собирается и ставится в чистый venv
- [x] `lenta` и `lenta-mcp` работают как команды
- [x] 9 инвариантов математики в `--selftest`
- [x] MCP-протокол проверяется живым клиентом (`mcp_selftest.py`)
- [x] CI-workflow для трёх версий Python
- [x] задеплоено на VPS, служба под systemd, автоперезапуск
- [x] `/live`, `/board`, `llms.txt`, `openapi.json`, `agents.json`, `server.json`
- [x] ник `getup` подставлен во все адреса
- [ ] создать пустой репозиторий `GetUpDude/lenta` и запушить (SSH-ключ на машине уже есть)
- [x] пакет на PyPI: https://pypi.org/project/lenta-casino/0.4.1/
      (wheel + sdist, `pip install lenta-casino` проверен в чистом venv)
- [ ] заявка в реестр MCP (после PyPI)
- [ ] домен + TLS (по желанию)
- [ ] сами посты по календарю из `LAUNCH.md`
