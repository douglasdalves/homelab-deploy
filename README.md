# homelab-deploy

Agente para Linux com Python 3.11+, Docker Compose v2 ou superior e systemd de usuário.
Consulta a última release estável do GitHub e aceita apenas versões vMAJOR.MINOR.PATCH
maiores que a versão configurada. Cada serviço usa a imagem ghcr.io/dono/repositório
e uma variável exclusiva em uma linha simples do .env, como BOT_IMAGE_TAG=v1.0.1.

## Telegram Bot

O [guia de instala??o e migra??o](services/telegram-bot/README.md) descreve como
usar a imagem do GHCR sem manter o clone do bot no servidor. Para migrar uma
instala??o existente, preserve deploy.toml e use migrate_telegram.py.

## Consultar sem alterar o servidor

No servidor, como o usuário que opera o Docker, use ~/homelab-deploy.
Copie o exemplo apenas na primeira instalação.

```bash
cd ~/homelab-deploy
cp -n deploy.example.toml deploy.toml
python3 deploy.py
```

Revise os caminhos em deploy.toml. Repita [[projects]] para outros serviços.
A consulta compara a release com o .env. Ela não acessa o Docker nem envia mensagens.
Para repositório privado, exporte DEPLOY_GITHUB_TOKEN com leitura de conteúdo.
O Docker usa o login do usuário para imagens privadas. Para notificações opcionais,
defina DEPLOY_TELEGRAM_TOKEN e DEPLOY_CHAT_ID. Não versione credenciais.

## Aplicar

Faça backup privado do .env e .env.token antes da primeira execução.
Execute python3 deploy.py --apply para atualizar os serviços configurados.
O agente exige que a imagem em execução corresponda à tag local anterior.
Baixa a nova imagem antes da troca, substitui atomicamente a linha de versão
e recria só o serviço selecionado. A substituição cria um .env privado do usuário atual.
Use apenas arquivos regulares desse usuário. Não edite o .env durante a execução.

O agente observa a imagem e as reinicializações por pelo menos 30 segundos.
Se houver HEALTHCHECK, aguarda até cerca de 60 segundos por healthy.
Sem HEALTHCHECK, processo estável não garante resposta do Telegram ou MCP.
Em falha após a troca, tenta restaurar o arquivo e o serviço anteriores.
Não reverte dados, volumes ou migrações. Em caso de interrupção abrupta,
confira o .env e o container antes de retomar. O marcador .deploy-failed-SERVIÇO
na raiz do projeto bloqueia a repetição da mesma versão. Remova-o só após investigar.

## Agendar depois do teste manual

Se necessário, configure as variáveis acima em ~/.config/homelab-deploy.env
com permissão 600, uma por linha sem export. O timer aplica atualizações
automaticamente um minuto após ativado e cinco minutos após cada execução.

```bash
mkdir -p ~/.config/systemd/user
install -m 644 homelab-deploy.service homelab-deploy.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now homelab-deploy.timer
journalctl --user -u homelab-deploy.service -n 30
```

Confira loginctl show-user "$USER" -p Linger para verificar se o gerenciador
de usuário permanece ativo após logout. Para interromper novas execuções,
use systemctl --user disable --now homelab-deploy.timer.

## Testes locais

Execute python3 -m unittest -v. Os testes simulam Docker e GitHub.

## Alertas da API do GitHub

Com --apply, o agente envia uma mensagem por erro HTTP consecutivo de mesmo
status para cada par de repositório e serviço. As tentativas continuam no log.
O arquivo .deploy-alert-* na pasta do projeto guarda o alerta entre execuções.
Uma consulta bem-sucedida gera um aviso de recuperação, mesmo sem nova versão.
A consulta manual sem --apply não altera os alertas.
