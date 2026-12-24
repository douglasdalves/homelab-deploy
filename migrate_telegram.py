"""Migrate the existing Telegram Compose project without pulling a new image."""

import argparse
import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path

from deploy import docker, replace_env, verify, version

SERVICE = "telegram-bot"
PROJECT = "homelab-telegram-bot"
REPO = "douglasdalves/" + PROJECT
OLD_COMPOSE = "infra/compose.ghcr.yaml"
NEW_DIR = "~/homelab-deploy/services/telegram-bot"
TIMER = "homelab-deploy.timer"


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def change_config(raw, old, new):
    text = raw.decode()
    expected = tomllib.loads(text)
    projects = expected["projects"]
    indexes = [i for i, p in enumerate(projects) if p["service"] == SERVICE]
    require(len(indexes) == 1, "Esperado um projeto telegram-bot")
    index = indexes[0]
    cfg = projects[index]
    require(
        cfg["repo"] == REPO
        and cfg["variable"] == "BOT_IMAGE_TAG"
        and Path(cfg["directory"]).expanduser().resolve() == old
        and cfg["compose"] == OLD_COMPOSE,
        "Projeto de origem inesperado",
    )
    blocks = re.split(r"(?m)(?=^\[\[projects\]\])", text)
    require(len(blocks) == len(projects) + 1, "Use uma linha [[projects]] por projeto")
    for name, value in (("directory", new.as_posix()), ("compose", "compose.yaml")):
        cfg[name] = value
        blocks[index + 1], count = re.subn(
            rf"""(?m)^([ \t]*{name}[ \t]*=[ \t]*)(?:'[^'\n]*'|"[^"\n]*")""",
            lambda m, value=value: m[1] + '"' + value + '"',
            blocks[index + 1],
        )
        require(count == 1, f"Verifique {name} no deploy.toml")
    changed = "".join(blocks)
    require(tomllib.loads(changed) == expected, "Alteração inesperada no TOML")
    return changed.encode()


def prepare_env(raw):
    tags = re.findall(rb"(?m)^BOT_IMAGE_TAG=([^\r\n]+)", raw)
    require(len(tags) == 1, "Verifique BOT_IMAGE_TAG no .env")
    tag = tags[0].decode()
    version(tag)
    updated, count = re.subn(
        rb"(?m)^COMPOSE_FILE=[^\r\n]*", b"COMPOSE_FILE=compose.yaml", raw
    )
    require(count <= 1, "COMPOSE_FILE duplicado")
    if not count:
        updated = b"COMPOSE_FILE=compose.yaml\n" + raw
    return updated, f"ghcr.io/{REPO}:{tag}"


def read_regular(path):
    require(path.is_file() and not path.is_symlink(), f"Arquivo inválido: {path}")
    return path.read_bytes()


def compose(file):
    return ["compose", "--env-file", ".env", "-f", file]


def service_settings(root, file):
    model = json.loads(docker(root, *compose(file), "config", "--format", "json"))
    require(model["name"] == PROJECT, "Projeto Compose divergente")
    service = model["services"][SERVICE]
    service["environment"].pop("COMPOSE_FILE", None)
    return service


def check_container(root, file, image, image_id):
    args = compose(file)
    require(
        docker(root, *args, "config", "--images", SERVICE) == image, "Tag divergente"
    )
    cid = docker(root, *args, "ps", "-q", SERVICE)
    require(cid and "\n" not in cid, "Esperado um único bot ativo")
    fmt = '{{.Image}}|{{.Config.Image}}|{{index .Config.Labels "com.docker.compose.project"}}|{{index .Config.Labels "com.docker.compose.project.working_dir"}}'
    actual = docker(root, "inspect", "--format", fmt, cid)
    allowed = [(root / file).parent]
    if file == OLD_COMPOSE:
        allowed.append(root)
    require(
        actual in {f"{image_id}|{image}|{PROJECT}|{folder}" for folder in allowed},
        "Imagem, projeto ou diretório do container divergente",
    )


def recreate(root, file, image, image_id):
    args = compose(file)
    docker(
        root,
        *args,
        "up",
        "-d",
        "--no-deps",
        "--force-recreate",
        "--no-build",
        "--pull",
        "never",
        SERVICE,
    )
    check_container(root, file, image, image_id)
    verify(root, args, SERVICE, image)


def migrate(base, old, new, apply):
    config = base / "deploy.toml"
    original = read_regular(config)
    updated = change_config(original, old, new)
    source = {
        name: read_regular(old / name) for name in (".env", ".env.token", OLD_COMPOSE)
    }
    env, image = prepare_env(source[".env"])
    files = {".env": env, ".env.token": source[".env.token"]}
    for marker in [old / ".deploy-failed-telegram-bot", *old.glob(".deploy-alert-*")]:
        if marker.exists():
            files[marker.name] = read_regular(marker)
    manifest = read_regular(new / "compose.yaml")
    require(not new.is_symlink() and new.resolve() == new, "Destino inválido")
    for name in files:
        path = new / name
        require(
            not path.exists() and not path.is_symlink(), f"Destino já existe: {path}"
        )
        subprocess.run(
            ["git", "check-ignore", "-q", "--", str(path)], cwd=base, check=True
        )
    image_id = docker(old, "image", "inspect", "--format", "{{.Id}}", image)
    check_container(old, OLD_COMPOSE, image, image_id)
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp)
        (stage / "compose.yaml").write_bytes(manifest)
        for name, data in files.items():
            (stage / name).write_bytes(data)
        require(
            docker(stage, *compose("compose.yaml"), "config", "--images", SERVICE)
            == image,
            "O novo Compose não resolve a mesma imagem",
        )
        require(
            service_settings(old, OLD_COMPOSE)
            == service_settings(stage, "compose.yaml"),
            "Configuracoes dos servicos divergentes",
        )
    print(f"Imagem preservada: {image}", flush=True)
    if not apply:
        return

    backup = Path(tempfile.mkdtemp(prefix="backup-telegram-", dir=base.parent))
    print(f"Backup privado: {backup}", flush=True)
    (backup / "deploy.toml").write_bytes(original)
    for name, data in source.items():
        (backup / Path(name).name).write_bytes(data)
    created = []
    attempted = False
    try:
        for name, data in files.items():
            path = new / name
            with path.open("xb") as dest:
                created.append(path)
                dest.write(data)
        attempted = True
        recreate(new, "compose.yaml", image, image_id)
        replace_env(config, original, updated)
    except BaseException:
        if config.read_bytes() == updated:
            replace_env(config, updated, original)
        if attempted:
            print("Restaurando o Compose antigo", flush=True)
            recreate(old, OLD_COMPOSE, image, image_id)
        for path in created:
            path.unlink()
        raise
    print("Migração concluída. Confira /versao e /status antes de arquivar o clone.")


def main():
    import fcntl

    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    base = Path(__file__).resolve().parent
    old = Path.home() / PROJECT
    new = Path(NEW_DIR).expanduser()
    require(base == Path.home() / "homelab-deploy", "Use ~/homelab-deploy")
    require(not old.is_symlink(), "Clone antigo não pode ser link")
    require(
        not any(
            k in os.environ
            for k in ("BOT_IMAGE_TAG", "COMPOSE_FILE", "COMPOSE_PROJECT_NAME")
        ),
        "Remova variáveis de Compose e de versão exportadas no shell",
    )
    systemctl = ["systemctl", "--user"]
    active = (
        args.apply
        and subprocess.check_output(
            [*systemctl, "show", TIMER, "-p", "ActiveState", "--value"], text=True
        ).strip()
        == "active"
    )
    if active:
        subprocess.run([*systemctl, "stop", TIMER], check=True)
    try:
        with (base / "deploy.toml").open("rb") as config:
            fcntl.flock(config, fcntl.LOCK_EX)
            migrate(base, old, new, args.apply)
    finally:
        if active:
            subprocess.run([*systemctl, "start", TIMER], check=True)


if __name__ == "__main__":
    main()
