# Telegram Bot no servidor

O código e o build ficam no repositório homelab-telegram-bot. O servidor usa
a imagem do GHCR e os arquivos abaixo no clone do homelab-deploy.

```text
~/homelab-deploy/
├── deploy.toml                   (privado)
└── services/telegram-bot/
    ├── compose.yaml              (versionado)
    ├── .env                      (privado)
    └── .env.token                (privado)
```

## Migrar o container existente

Use o usuário que já executa o Docker e o timer. Atualize o homelab-deploy
com /deploy_infra ou git pull --ff-only. Não substitua o deploy.toml atual.
O bot antigo precisa estar ativo via infra/compose.ghcr.yaml, sem outra
instância no systemd. Remova homelab-telegram-bot de DEPLOY_SERVICES no MCP.
Evite outros deploys e edições de configuração durante a troca.

```bash
cd ~/homelab-deploy
git -C ~/homelab-telegram-bot status --short --ignored
unset BOT_IMAGE_TAG COMPOSE_FILE COMPOSE_PROJECT_NAME
python3 migrate_telegram.py
```

A prévia confere o projeto, a imagem, os arquivos e o destino sem recriar o
container. Confira se há outros dados locais no clone antigo a preservar.
A aplicação causa uma breve interrupção no polling.

```bash
python3 migrate_telegram.py --apply
```

O script pausa o timer se estiver ativo, aguarda o bloqueio do agente e
cria um backup privado em ~/backup-telegram-* com deploy.toml, o Compose
antigo e os arquivos de ambiente. Preserva BOT_IMAGE_TAG, ajusta COMPOSE_FILE
e transfere os marcadores do agente. Recria o mesmo serviço sem build ou pull.
Só altera o deploy.toml após validar a nova instância. Em falha na troca,
tenta restaurar o container antigo. Ao sair, reativa o timer se estava ativo.
Se houver interrupção abrupta, confira o estado do timer e do container antes
de continuar. Não compartilhe o backup nem a saída de docker compose config
sem filtros.

## Validar antes de retirar o clone

```bash
cd ~/homelab-deploy
python3 deploy.py
systemctl --user is-active homelab-deploy.timer
docker inspect dc-app-telegram-bot --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}} {{.Config.Image}} {{.State.Health.Status}}'
cd services/telegram-bot
docker compose config --images
docker compose ps
```

Confira o novo diretório, a tag e o estado healthy. Teste /versao e /status
no Telegram e confira o próximo ciclo no journal. Uma consulta manual sem
token pode atingir o limite da API do GitHub. O timer carrega seu próprio
arquivo de ambiente.

Depois da validação, guarde o clone antigo temporariamente em um diretório
privado, sem iniciar outra instância. O backup inclui segredos.

```bash
cd ~
archive=$(mktemp -d "$HOME/telegram-anterior-XXXXXXXX") &&
  mv -- "$HOME/homelab-telegram-bot" "$archive/"
```

Remova o clone arquivado somente após conferir que o próximo deploy automático
funciona no novo caminho e que não há dados locais exclusivos.

## Instalação nova

Copie deploy.example.toml para deploy.toml apenas na primeira instalação.
Em services/telegram-bot, crie .env com COMPOSE_FILE=compose.yaml,
BOT_IMAGE_TAG apontando para uma release existente, MCP_URL e
TELEGRAM_ALLOWED_USER_ID. Crie .env.token com TELEGRAM_BOT_TOKEN.
Use permissões 600 nos dois arquivos. Para imagens privadas, autentique o
usuário do Docker no GHCR. Execute docker compose config --quiet e
docker compose up -d antes de habilitar o timer.
