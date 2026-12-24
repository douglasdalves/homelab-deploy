"""Atualiza serviços Compose a partir de releases estáveis do GitHub."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import tomllib
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def version(tag):
    if not re.fullmatch(r"v(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", tag):
        raise ValueError("versão inválida")
    return tuple(map(int, tag[1:].split(".")))


def latest(repo):
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
        raise ValueError("repositório inválido")
    request = Request(f"https://api.github.com/repos/{repo}/releases/latest")
    if token := os.getenv("DEPLOY_GITHUB_TOKEN"):
        request.add_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=20) as response:
        data = json.load(response)
    if data["draft"] or data["prerelease"]:
        raise ValueError("release instável")
    return data["tag_name"]


def report(message):
    print(message, flush=True)
    token = os.getenv("DEPLOY_TELEGRAM_TOKEN")
    chat = os.getenv("DEPLOY_CHAT_ID")
    if not (token and chat):
        return
    try:
        body = urlencode({"chat_id": chat, "text": message}).encode()
        with urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                     data=body, timeout=15) as response:
            if not json.load(response)["ok"]:
                raise ValueError
            return True
    except (OSError, ValueError, TypeError, AttributeError):
        print("Falha ao notificar pelo Telegram", flush=True)


def github_reason(error):
    if error.code != 403:
        return f"HTTP {error.code}"
    headers = error.headers or {}
    try:
        body = error.read(4096).lower()
    except OSError:
        body = b""
    if headers.get("X-RateLimit-Remaining") == "0":
        cause = "limite da API esgotado"
    elif b"secondary rate limit" in body or headers.get("Retry-After"):
        cause = "limite secundário da API"
    elif b"rate limit" in body:
        cause = "limite da API"
    elif b"resource not accessible" in body or b"insufficient" in body:
        cause = "permissão insuficiente"
    else:
        cause = "acesso negado, motivo não identificado"
    auth = "com token" if os.getenv("DEPLOY_GITHUB_TOKEN") else "sem token"
    return f"HTTP 403, {cause}, {auth}"


def check_release(cfg, root, apply):
    repo, service = cfg["repo"], cfg["service"]
    if not apply:
        return latest(repo)
    key = hashlib.sha256(f"{repo}/{service}".encode()).hexdigest()
    marker = root / f".deploy-alert-{key}"
    try:
        tag = latest(repo)
    except HTTPError as error:
        message = f"Falha ao consultar releases de {service} no GitHub ({github_reason(error)})"
        try:
            previous = marker.read_text() if marker.exists() else ""
            if previous in (message, f"Falha ao consultar releases de {service} no GitHub (HTTP {error.code})"):
                if previous != message:
                    marker.write_text(message)
                print(message, flush=True)
            elif report(message):
                marker.write_text(message)
        except OSError:
            print(f"Falha ao acessar estado de alerta de {service}", flush=True)
        raise
    try:
        if marker.exists() and report(f"Consulta de releases de {service} normalizada no GitHub."):
            marker.unlink()
    except OSError:
        print(f"Falha ao limpar alerta de {service}", flush=True)
    return tag


def docker(root, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("DEPLOY_")}
    return subprocess.run(
        ["docker", *args], cwd=root, env=env, check=True,
        capture_output=True, text=True, timeout=180,
    ).stdout.strip()


def replace_env(path, before, after):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
        tmp.write(after)
    try:
        if path.is_symlink() or path.read_bytes() != before:
            raise RuntimeError("configuração alterada")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def verify(root, compose, service, image):
    expected = docker(root, "image", "inspect", "--format", "{{.Id}}", image)
    cid = docker(root, *compose, "ps", "-q", service)
    if not cid or "\n" in cid:
        raise RuntimeError("instância ausente ou duplicada")
    for attempt in range(13):
        obj = json.loads(docker(root, "inspect", cid))[0]
        state = obj["State"]
        health = state.get("Health", {}).get("Status")
        if (obj["Image"] != expected or not state["Running"]
                or obj["RestartCount"] or health == "unhealthy"):
            raise RuntimeError("container instável")
        if attempt >= 6 and health in (None, "healthy"):
            return
        time.sleep(5)
    raise RuntimeError("tempo de saúde excedido")


def update(cfg, apply):
    root = Path(cfg["directory"]).expanduser().resolve(strict=True)
    service, key = cfg["service"], cfg["variable"]
    if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", key) or key in os.environ:
        raise ValueError("variável inválida ou sobrescrita")
    if not re.fullmatch(r"[\w][\w.-]*", service):
        raise ValueError("serviço inválido")
    path = root / ".env"
    original = path.read_bytes()
    pattern = rb"(?m)^" + key.encode() + rb"=([^\r\n]+)"
    match, = re.finditer(pattern, original)
    old = match[1].decode()
    new = check_release(cfg, root, apply)
    if version(new) <= version(old):
        print(f"{service} mantido em {old}", flush=True)
        return
    print(f"{service} disponível {old} → {new}", flush=True)
    if not apply:
        return
    failed = root / f".deploy-failed-{service}"
    if failed.exists() and failed.read_text().strip() == new:
        print("Versão bloqueada após falha", flush=True)
        return
    compose = ["compose", "--env-file", ".env", "-f", cfg["compose"]]
    repo = "ghcr.io/" + cfg["repo"].lower()
    previous, target = f"{repo}:{old}", f"{repo}:{new}"
    if docker(root, *compose, "config", "--images", service) != previous:
        raise RuntimeError("imagem atual divergente")
    cid = docker(root, *compose, "ps", "-q", service)
    active = docker(root, "inspect", "--format", "{{.Image}}", cid)
    if active != docker(root, "image", "inspect", "--format", "{{.Id}}", previous):
        raise RuntimeError("rollback indisponível")
    docker(root, "pull", target)
    changed = original[:match.start(1)] + new.encode() + original[match.end(1):]
    up = [*compose, "up", "-d", "--no-deps", "--no-build", "--pull", "never", service]
    failed.write_text(new)
    replace_env(path, original, changed)
    try:
        if docker(root, *compose, "config", "--images", service) != target:
            raise RuntimeError("imagem de destino divergente")
        docker(root, *up)
        verify(root, compose, service, target)
    except Exception:  # noqa: BLE001 - qualquer falha após a troca exige rollback
        try:
            replace_env(path, changed, original)
            docker(root, *up)
            verify(root, compose, service, previous)
        except Exception:
            report(f"{service} falhou em {new}. Confira o rollback manualmente.")
            raise
        report(f"{service} falhou em {new}. Restaurado {old}.")
        return False
    failed.unlink(missing_ok=True)
    report(f"{service} atualizado de {old} para {new}.")
    return True


def main():
    import fcntl

    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--config", type=Path, default=Path("deploy.toml"))
    args = parser.parse_args()
    status = 0
    with args.config.open("rb") as config:
        fcntl.flock(config, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for cfg in tomllib.load(config)["projects"]:
            try:
                if update(cfg, args.apply) is False:
                    status = 1
            except HTTPError as error:
                if not args.apply:
                    print(f"Falha em {cfg.get('service', '?')} ({github_reason(error)})")
                status = 1
            except Exception as error:  # noqa: BLE001 - isolar falhas por projeto
                reason = type(error).__name__
                message = f"Falha em {cfg.get('service', '?')} ({reason})"
                if args.apply:
                    report(message)
                else:
                    print(message)
                status = 1
    return status


if __name__ == "__main__":
    raise SystemExit(main())
