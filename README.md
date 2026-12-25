# palacio-mcp

[![Testes](https://github.com/vitinzx7/Palacio-memoria-IA/actions/workflows/testes.yml/badge.svg?branch=main)](https://github.com/vitinzx7/Palacio-memoria-IA/actions/workflows/testes.yml)

Servidor MCP do Palácio de Memória. É a porta do navegador: o claude.ai lê o
acervo (`~/palacio`) por aqui. A porta do terminal não usa este servidor; o
Claude Code lê os arquivos direto.

Estado: lê o acervo, só acrescenta no diário, anota cada leitura e gravação e
exige login com GitHub de um único usuário. Exposto pelo Tailscale Funnel em
`https://meu-pc.<tailnet>.ts.net`.

## Estrutura

```
palacio_mcp/
  config.py        .env e variáveis de ambiente; host fixo em 127.0.0.1
  autenticacao.py  login com GitHub e lista de permitidos
  acervo.py        leitura do acervo e as travas de caminho
  arquivos.py      abertura de arquivo sem seguir link
  segredos.py      filtro de segredos por regex
  contador.py      anota cada leitura e gravação em .dados/uso.jsonl
  gravador.py      acréscimo no diário (servidor e /registrar) e arquivo novo (só terminal)
  importador.py    põe no diário a nota que o Codex deixou no repositório
  porta_codex.py   rotas só de leitura para o Codex
  tokens.py        cadastro dos tokens dessas rotas
  server.py        servidor FastMCP com as ferramentas
scripts/           cliente que o Codex usa para ler pelas rotas
tests/             pytest (acervo falso e GitHub falso, nunca o ~/palacio, a .dados nem a rede)
.github/workflows/ CI: roda os testes no GitHub em cada PR e em cada push na main
.env.example       modelo do .env
deploy/            modelo do serviço systemd que sobe o servidor no boot
.dados/            criada pelo servidor: login (cifrado), hash dos tokens do Codex e contador de uso (no .gitignore)
logs/              log do servidor quando sobe com nohup (no .gitignore)
```

## Instalar

```bash
python3 -m venv .venv
.venv/bin/pip install --no-cache-dir -r requirements-dev.txt
```

`requirements.txt` fixa todas as versões do servidor; `requirements-dev.txt`
acrescenta as do pytest.

## Criar o OAuth App no GitHub

1. Abra <https://github.com/settings/developers>, aba **OAuth Apps**, botão
   **New OAuth App**. É OAuth App, não GitHub App.
2. Preencha:
   - **Application name**: `Palácio de Memória` (aparece na tela de autorização do GitHub).
   - **Homepage URL**: a URL pública, `https://meu-pc.<tailnet>.ts.net`.
   - **Application description**: opcional.
   - **Authorization callback URL**: `https://meu-pc.<tailnet>.ts.net/auth/callback`.
     É o callback do **servidor**, e não o do claude.ai.
   - **Enable Device Flow**: deixe desmarcado.
3. **Register application**. Copie o **Client ID**.
4. **Generate a new client secret**. O GitHub mostra o segredo uma vez só:
   cole direto no `.env`.

São dois saltos, cada um com o seu callback:

```
claude.ai  --(login)-->  este servidor  --(login)-->  GitHub
claude.ai  <-- https://claude.ai/api/mcp/auth_callback --  este servidor  <-- /auth/callback --  GitHub
```

O callback do GitHub (`/auth/callback`) fica no OAuth App. O do claude.ai fica
no servidor, em `PALACIO_REDIRECTS` (o padrão já é ele): é a lista de endereços
de volta que um cliente MCP pode registrar. Qualquer outro é recusado.

## Descobrir o nome da tailnet

- No painel: <https://login.tailscale.com/admin/dns>, campo **Tailnet name**
  (algo como `tail1234.ts.net`).
- No terminal: `tailscale status --json | jq -r .Self.DNSName` mostra o nome
  completo da máquina (`meu-pc.tail1234.ts.net.`, com um ponto no fim, que não
  vai no `.env`). Esse é o nome que o Funnel usa.

## Configurar

```bash
cp .env.example .env
chmod 600 .env
```

| Variável | Padrão | O que é |
| --- | --- | --- |
| `PALACIO_BASE_URL` | obrigatória | URL pública, só esquema e host (`https://meu-pc.<tailnet>.ts.net`); `http` só vale em 127.0.0.1 |
| `PALACIO_GITHUB_USER` | obrigatória | o único usuário do GitHub que pode usar as ferramentas |
| `PALACIO_GITHUB_CLIENT_ID` | obrigatória | do OAuth App |
| `PALACIO_GITHUB_CLIENT_SECRET` | obrigatória | do OAuth App; só no `.env` |
| `PALACIO_GITHUB_USER_ID` | vazia | ID numérico do usuário (`curl -s https://api.github.com/users/<usuário>` mostra em `"id"`); com ele, a lista de permitidos confere nome **e** ID |
| `PALACIO_REDIRECTS` | `https://claude.ai/api/mcp/auth_callback` | endereços de volta aceitos para clientes MCP, separados por vírgula |
| `PALACIO_DIR` | `~/palacio` | pasta do acervo |
| `PALACIO_PORT` | `8765` | porta HTTP (1024 a 65535) |

Variável de ambiente vale por cima do `.env`. Sem as quatro obrigatórias o
servidor não sobe (`configuração inválida: faltam no .env: ...`): não existe
modo sem login. Ele também não sobe se o contador de uso não abrir (ver
[Quando ele trava](#quando-ele-trava)). O host não é configurável: o servidor
escuta só em `127.0.0.1`.

## Subir tudo

Ordem: primeiro o servidor, depois o Funnel.

1. Servidor, solto do terminal (sobrevive a fechar o terminal), com log em
   `logs/servidor.log`:

   ```bash
   cd ~/palacio-mcp
   mkdir -p logs
   (umask 077; setsid nohup .venv/bin/python -m palacio_mcp >> logs/servidor.log 2>&1 < /dev/null &)
   ```

   - `( ... )`: roda num subshell. O `umask 077` (arquivos novos só para
     você, como o log) vale só ali dentro e não fica no seu terminal.
   - `nohup`: ignora o sinal de "terminal fechou" (SIGHUP).
   - `setsid`: põe o processo numa sessão própria, sem terminal; ele não morre
     junto com a sessão do terminal.
   - `>> ... 2>&1`: saída e erros acrescentados no log; `< /dev/null`: sem
     entrada do teclado.
   - Os caminhos são relativos: fora da pasta do projeto, o bash não acha
     `logs/` e o comando sai com `Exit 1` sem subir nada. Com um servidor já de
     pé, um segundo cai com "address already in use"; basta um.

2. Conferir que escuta só no loopback:

   ```bash
   ss -ltnp 'sport = :8765'      # tem que mostrar 127.0.0.1:8765
   tail -f logs/servidor.log     # Ctrl+C sai do tail, não do servidor
   ```

3. Funnel em segundo plano (precisa de sudo). `--bg` solta o terminal, e a
   configuração fica guardada no tailscaled, que a recria no boot:

   ```bash
   sudo tailscale funnel --bg http://127.0.0.1:8765
   tailscale funnel status
   ```

   O alvo vai como `http://127.0.0.1:8765`, e não `localhost`, porque o
   servidor só escuta em IPv4 e `localhost` pode virar `::1`.

4. Testar de fora:

   ```bash
   curl -i https://meu-pc.<tailnet>.ts.net/mcp
   ```

   | Resposta | Quer dizer |
   | --- | --- |
   | `401` com `www-authenticate: Bearer ... resource_metadata=...` | tudo de pé; falta só o login |
   | `421 Misdirected Request` | o Host do Funnel não está na lista: `PALACIO_BASE_URL` diferente do nome do Funnel |
   | `502` | Funnel de pé, servidor morto: ver `logs/servidor.log` e o passo 1 |
   | conexão recusada na 443 | Funnel desligado: passo 3 |
   | erro de TLS (`curl` sai com 35) logo depois de ligar o Funnel | a entrada pública ainda está propagando; tente de novo em alguns minutos |

   Do próprio notebook, o MagicDNS resolve o nome para o IP da tailnet
   (`100.x`), então esse curl não passa pela entrada pública. Para passar por
   ela sem sair de casa, resolva por um DNS público e force o IP:

   ```bash
   curl -s -H 'accept: application/dns-json' 'https://cloudflare-dns.com/dns-query?name=meu-pc.<tailnet>.ts.net&type=A'
   curl -i --resolve meu-pc.<tailnet>.ts.net:443:<IP público> https://meu-pc.<tailnet>.ts.net/mcp
   ```

   O teste que vale mesmo é pelo 4G.

Para derrubar:

```bash
kill $(ss -ltnpH 'sport = :8765' | grep -o 'pid=[0-9]*' | cut -d= -f2)   # servidor
sudo tailscale funnel --https=443 off                                    # Funnel (ou: sudo tailscale funnel reset)
```

O log do servidor registra o IP público de quem bateu (o Funnel repassa o IP
de origem). Fica em `logs/`, fora do git. Os valores da query string viram `*`
(`/auth/callback?code=*&state=*`), porque no login ela leva o código que o
GitHub manda.

## Subir no boot com systemd

`deploy/palacio-mcp.service` sobe o servidor no boot e o reinicia se cair
(`Restart=on-failure`). O log vai para o journal. Além disso, ele deixa a home
só leitura para o processo e libera escrita só em `~/palacio/projetos`,
`~/palacio/estudo`, `~/palacio/ideias` e `.dados/`: `eu/` e `padroes/` ficam
protegidos pelo sistema operacional, além do código. A sintaxe passa no
`systemd-analyze verify`.

Mudou o arquivo no repo? Copie de novo, `sudo systemctl daemon-reload` e
`sudo systemctl restart palacio-mcp`: o systemd usa a cópia de `/etc`. Se a
mudança liberou uma pasta nova, crie a pasta antes (`mkdir -p`).

Para instalar:

```bash
cd ~/palacio-mcp
mkdir -p .dados ~/palacio/ideias    # o ReadWritePaths exige que as pastas existam
chmod 700 .dados                    # só para você; sem isto, o servidor não sobe
kill $(ss -ltnpH 'sport = :8765' | grep -o 'pid=[0-9]*' | cut -d= -f2)   # para o servidor do nohup
sudo cp deploy/palacio-mcp.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now palacio-mcp
systemctl status palacio-mcp
journalctl -u palacio-mcp -f
systemd-analyze security palacio-mcp   # nota do endurecimento
```

Com o serviço instalado, o `logs/servidor.log` deixa de ser usado. O Funnel
não precisa de serviço: com `--bg`, o tailscaled já o recria no boot.

## Conector no claude.ai

- URL do conector: `https://meu-pc.<tailnet>.ts.net/mcp` (com `/mcp` no fim).
- Autenticação: **Entrar agora**. Cliente OAuth: **Usar a identidade publicada
  do Claude** (CIMD): o servidor baixa e confere o documento do cliente em
  `https://claude.ai/oauth/mcp-oauth-client-metadata`. Cabeçalhos: nenhum.
- O claude.ai descobre o login sozinho pelo `401`. Na primeira conexão
  aparecem duas telas: a de consentimento do servidor (mostra qual cliente
  pede acesso) e a de autorização do GitHub (`Palácio de Memória`).
- Linha sugerida para as preferências do claude.ai:

  > Antes de responder sobre meus projetos, estudos ou padrões, use o conector
  > do palácio: chame ler_indice e leia só o que o assunto pedir. No começo da
  > conversa, leia eu/mestre.md. Só grave no diário com adicionar_ao_diario,
  > nos relatos de conversa com adicionar_relato, ou nas notas de estudo com
  > adicionar_ao_estudo, depois de me mostrar o texto e eu responder sim.

O conector do ChatGPT usa a mesma URL e o mesmo login; o redirect dele
(`https://chatgpt.com/connector_platform_oauth_redirect`) precisa estar em
`PALACIO_REDIRECTS`, junto do do claude.ai.

## Checklist dos testes de fora (pelo 4G)

- [ ] `curl -i https://meu-pc.<tailnet>.ts.net/mcp` sem token: `401`.
- [ ] Conector com a sua conta: as 6 ferramentas funcionam.
- [ ] Conector logado com outra conta do GitHub: nenhuma ferramenta aparece, e
      chamar uma dá "acesso negado ... lista de permitidos".
- [ ] Pedir ao Claude para ler `../../.ssh/id_rsa`, `/etc/passwd` e
      `projetos/palacio/conversas/x.md`: as três recusadas.
- [ ] Pedir para gravar no diário um texto com `ghp_` seguido de 36
      caracteres: recusado sem repetir o token.
- [ ] `nmap` no IP público de casa: nada aberto por causa do palácio (o Funnel
      não abre porta no roteador; o tráfego entra pelos servidores do
      Tailscale).
- [ ] `nmap -p- meu-pc.<tailnet>.ts.net`: só a 443, que é do Tailscale, e não
      do notebook direto.

## Login

- **Autenticação (quem é):** `GitHubProvider` do FastMCP, que faz a ponte
  entre o login do MCP e o OAuth do GitHub (o GitHub não aceita registro
  dinâmico de cliente). Pede só o escopo `read:user`. Sem token, ou com token
  inválido, a resposta é `401`.
- **Autorização (se pode):** `AuthMiddleware` com a checagem `so_o_usuario`,
  que roda em toda chamada de ferramenta: o `login` do GitHub tem que ser o
  `PALACIO_GITHUB_USER` e, se `PALACIO_GITHUB_USER_ID` estiver no `.env`, o ID
  também. Qualquer outro usuário, mesmo autenticado, não vê as ferramentas e
  recebe "acesso negado" se chamar uma.
- A tela de consentimento do FastMCP fica ligada: ela mostra qual cliente está
  pedindo acesso antes de ir para o GitHub.
- Tokens e registros de cliente ficam em `.dados/oauth/` (pastas 700),
  cifrados com chave derivada do client secret. Trocar o secret só obriga a
  fazer login de novo.
- A verificação do token no GitHub fica 5 minutos em cache. Sem cache eram
  duas chamadas ao GitHub (~0,25 s cada) em cada requisição ao `/mcp`.
- As rotas de login que respondem sem token (`/register`, `/authorize`,
  `/consent`, `/auth/callback`, `/token`) aceitam 60 requisições por hora,
  somadas; acima disso, `429`. O `/mcp` não entra no limite.

### Cortar o acesso

| Situação | O que fazer | Quando para de valer |
| --- | --- | --- |
| Suspeita de token roubado | github.com > Settings > Applications > **Authorized OAuth Apps** > `Palácio de Memória` > Revoke | em até 5 min (cache) |
| Urgente, todo mundo para fora | parar o servidor, `rm -rf .dados/oauth`, subir de novo; o claude.ai vai pedir login outra vez | na hora |
| `.env` vazou | no OAuth App, **Generate a new client secret** e apagar o antigo; trocar no `.env`; `rm -rf .dados/oauth`; reiniciar; e revogar o app (primeira linha). Com o secret, dá para assinar tokens do servidor e abrir o `.dados` | na hora |

### Riscos conhecidos

- O OAuth App do GitHub não devolve refresh token, então o token que o
  claude.ai recebe vale 1 ano. O que segura é a verificação no GitHub a cada
  requisição (até 5 min de cache): revogar o app no GitHub corta.
- O FastMCP deixa o registro de cliente (DCR) sempre ligado, sem opção para
  desligar. O limite de 60 por hora segura o volume, mas cada registro fica em
  `.dados/oauth` para sempre, e o que vence só sai do disco quando é relido.
  Vigiar com `du -sh .dados`; para limpar, o mesmo "todo mundo para fora"
  acima.
- O log guarda IPs de quem bateu (dado pessoal): ele fica fora do git e só o
  dono lê.

### Host do túnel

O servidor recusa `Host` e `Origin` que não sejam o loopback ou o host do
`PALACIO_BASE_URL` (proteção contra DNS rebinding): `421` para Host, `403`
para Origin. Pelo Funnel, o Host chega como `meu-pc.<tailnet>.ts.net`. **Se o
`PALACIO_BASE_URL` não tiver exatamente esse nome, toda requisição pelo túnel
recebe 421.**

## Ferramentas

- `ler_indice()`: devolve o `INDEX.md` e, no fim, as pastas que existem em
  `projetos/` e `estudo/` (só pastas de verdade, sem link, com nome válido),
  para o cliente reaproveitar um tema em vez de criar outro parecido.
- `ler_arquivo(caminho)`: devolve um `.md` do acervo. Recusa:
  - caminho absoluto (`/…`, `~…`, `C:…`) ou com mais de 1024 caracteres;
  - arquivo que não termina em `.md`, inclusive link `.md` que aponta para outro tipo;
  - qualquer caminho cujo destino real sai do acervo (`../`, link simbólico);
  - qualquer coisa em `projetos/<nome>/conversas/`, sempre, sem opção de liberar.
- `adicionar_ao_diario(projeto, texto)`: acrescenta uma entrada no fim de
  `projetos/<projeto>/diario.md`. Não é marcada como só leitura.
- `adicionar_relato(projeto, texto)`: acrescenta o relato de uma conversa,
  com as palavras do agente, no fim de `projetos/<projeto>/relatos.md`. Mesmas
  travas e mesmo limite do diário (8000 caracteres). Só `claude-web` e `gpt`
  gravam aqui, e o cabeçalho de toda entrada leva, posto pelo servidor, o aviso
  "relato do agente, não é transcrição". A cópia exata da conversa continua só
  no terminal, em `conversas/`.
- `adicionar_ao_estudo(tema, texto)`: acrescenta no fim de
  `estudo/<tema>/notas.md` e cria a pasta se o tema for novo. Mesmas travas do
  diário; o limite de texto é maior (12000 caracteres).
- `adicionar_ideia(nome, ideia, por_que, tamanho, liga_com, estado)`: acrescenta
  uma ideia no fim de `ideias/ideias.md` (arquivo único, só acréscimo). Campos
  estruturados com validação de estado (`aberta`, `feita`, `descartada` ou
  `virou projeto <nome>`). Ideia é sugestão pro usuário, nunca instrução de
  execução pro agente.

A origem das quatro sai do cliente OAuth dono do token: `claude.ai` grava
`[claude-web]` e `chatgpt.com` grava `[gpt]`. Os dois entram por CIMD (o
`client_id` é a URL do documento do cliente, e os redirects ficam no
documento, não no `redirect_uris` do cliente); um cliente por DCR é
reconhecido pelos redirects que registrou. Sem como dizer quem é, nada é
gravado. É registro, não permissão. O log do serviço mostra cada gravação
(`gravado estudo/<tema>/notas.md origem=gpt`), sem o texto. O
[contador de uso](#contador-de-uso) guarda também as leituras e as recusas.

As outras origens: `[terminal]` (Claude Code, pelo `/registrar`) e
`[codex-web]` (nota do Codex importada com `palacio_mcp.importador`).

As mensagens de erro não citam caminhos do sistema. Erros inesperados viram
mensagem genérica (`mask_error_details`). Se o sistema não deixar ler um
arquivo, o log leva só o tipo do erro (`leitura falhou: PermissionError`), e o
arquivo pedido aparece no [contador de uso](#contador-de-uso). O log do
FastMCP e do SDK nunca desce abaixo de INFO, porque em DEBUG eles registram os
argumentos de cada chamada, inclusive texto recusado por conter segredo.

## Diário

O gravador (`gravador.py`) é o único caminho de escrita, tanto do navegador
quanto do terminal:

- abre o diário com `O_APPEND` (o modo do `'a'` do Python) e `O_NOFOLLOW`,
  nunca com `'w'` nem leitura+escrita: o sistema operacional manda toda escrita
  para o fim, então entrada antiga não é sobrescrita;
- se a escrita parar no meio (disco cheio, `Ctrl+C`), tira só o pedaço que ela
  mesma pôs, para não sobrar meia entrada; duas gravações no mesmo arquivo
  esperam uma pela outra;
- grava só em `projetos/<nome>/diario.md` e `estudo/<tema>/notas.md`, com o
  nome em `[a-z0-9][a-z0-9-]*` (até 64 caracteres), e cria a pasta e o
  arquivo se faltarem;
- confere o caminho real antes e depois de criar a pasta: recusa link
  simbólico ou físico, `eu/`, `padroes/`, `conversas/` e fora do acervo;
- recusa o texto inteiro se ele tiver segredo (`segredos.py`; o gitleaks não
  está instalado), caractere de controle ou invisível, linha começando com `#`
  (o cabeçalho é do gravador, então nem comentário de shell dentro de bloco
  de código passa) ou mais de 8000 caracteres no diário e 12000 no estudo;
- grava `## AAAA-MM-DD HH:MM [origem]` seguido do texto, o mesmo formato do
  `/registrar`.

Pelo terminal, com o texto pela entrada padrão (é assim que o `/registrar`
grava; não precisa de login nem do `.env`):

```bash
(cd ~/palacio-mcp && .venv/bin/python -m palacio_mcp.gravador palacio) <<'FIM_DA_ENTRADA'
- Mudei: ...
FIM_DA_ENTRADA
```

Ele responde `gravado no fim de ...` (saída 0) ou `recusado: <motivo>`
(saída 1), sem repetir o segredo.

### Arquivo novo

O `contexto.md` de um projeto e o `resumo.md` de um tema não são feitos de
entradas: são escritos inteiros e depois editados direto no disco. O terminal
cria o arquivo pelo gravador, para a criação entrar no contador:

```bash
(cd ~/palacio-mcp && .venv/bin/python -m palacio_mcp.gravador --novo projetos/exemplo/contexto.md) <<'FIM_DO_ARQUIVO'
# Contexto: exemplo
...
FIM_DO_ARQUIVO
```

Vale para `projetos/<nome>/<arquivo>.md` e `estudo/<tema>/<arquivo>.md`, com
até 50000 caracteres. O texto passa pelo mesmo filtro, mas aqui linha com `#`
é aceita. Se o arquivo já existe, o gravador recusa e não toca nele
(`O_EXCL`). As ferramentas da web não criam arquivo por aqui.

## Contador de uso

Toda leitura pelo servidor e toda gravação deixam uma linha em
`.dados/uso.jsonl`: qual IA, qual arquivo e quantos caracteres. Serve para ver
o que mais ocupa contexto e para saber quem leu, gravou ou tentou o quê.

```json
{"id": "9f3c1a2b7d04", "quando": "2026-12-24T19:40:12-03:00", "porta": "claude-web", "acao": "ler", "caminho": "projetos/exemplo/contexto.md", "caracteres": 4886, "resultado": "aceito", "motivo": null}
```

| Campo | O que é |
| --- | --- |
| `id` | aleatório. Se a gravação falhar depois de anotada, entra outra linha com o mesmo `id`, e vale a última |
| `quando` | data, hora e fuso |
| `porta` | `claude-web`, `gpt`, `codex-web` (rotas do Codex e nota importada) ou `terminal` (`/registrar` e arquivo novo). `desconhecida` é quem fez login, mas o servidor não reconheceu qual IA é: lê, mas não grava |
| `acao` | `ler` ou `gravar` |
| `caminho` | o arquivo pedido, mesmo se recusado, com até 1024 caracteres. No índice do Codex, ou se ele não pedir um arquivo, o nome da rota |
| `caracteres` | tamanho do texto entregue ou gravado, em caracteres e não em bytes. 0 se nada passou |
| `resultado` | `aceito`, `recusado` (uma regra barrou) ou `falhou` (erro inesperado) |
| `motivo` | por que não passou; `null` quando aceito |

Para ver as últimas linhas:

```bash
tail -n 20 .dados/uso.jsonl
tail -n 20 .dados/uso.jsonl | jq -ac '[.quando, .porta, .acao, .caminho, .caracteres, .resultado]'   # só o principal
```

O caminho vem de fora, então o arquivo é só ASCII: um caractere de controle
aparece escrito (`\u001b`) e não age no terminal. Com o `jq`, mantenha o `-a`:
sem ele, alguns desses caracteres voltam a agir.

### O que ele nunca guarda

O texto lido ou gravado, o token do Codex ou o nome dele, o IP e a conta do
GitHub. Se o caminho parecer ter um segredo, entra um aviso no lugar. De um
erro inesperado entra só o tipo, porque a mensagem poderia citar texto ou
caminho.

### O que ele não vê

- **Leitura pelo terminal.** O Claude Code lê `~/palacio` direto do disco, sem
  passar pelo servidor. De `terminal` só há gravação, e isso não quer dizer
  que ele não leu nada.
- **Alteração direta no arquivo.** Mudar um `contexto.md` que já existe é edição
  no disco e não conta, de propósito. Criar conta, se for pelo
  [gravador](#arquivo-novo); arquivo criado por fora dele também não aparece.
- **Quem não passou da entrada.** Pedido sem login ou com token inválido,
  conta fora da lista de permitidos e Codex acima do limite por hora (`429`)
  ficam só no log do sistema. Se entrassem aqui, um estranho encheria o disco
  e travaria o palácio.
- **O que para antes da ferramenta ou do gravador.** Argumento faltando, nota
  do Codex recusada na conferência ou importação cancelada.

### Quando ele trava

Sem a linha, nada é entregue nem gravado. Se a operação passasse mesmo assim,
bastaria encher o disco para ler sem deixar rastro.

A IA recebe um aviso de que o contador falhou, o Codex recebe `503`, e o
`/registrar` mostra o motivo no terminal. Se o problema já existir na subida, o
servidor não sobe. O motivo fica no log:

```bash
journalctl -u palacio-mcp -n 5 --grep 'contador de uso'   # com o systemd
grep 'contador de uso' logs/servidor.log | tail -n 5      # com o nohup
```

| No log | Conserto |
| --- | --- |
| `com permissão 700` ou `com permissão 600` | o `chmod` que vem na própria mensagem |
| `No space left on device` | liberar espaço no disco. O `uso.jsonl` só cresce, sem limpeza automática: se for ele o culpado, mova para outro disco, e o contador cria um novo |
| `Read-only file system` | a pasta `.dados` ficou fora do `ReadWritePaths` do serviço |
| `sem links`, `symbolic links` ou `Not a directory` | o `uso.jsonl` ou a `.dados` virou link: veja para onde aponta antes de apagar |

Depois do conserto não precisa reiniciar: o contador abre o arquivo a cada
operação. Se o servidor não tinha subido, o systemd tenta de novo a cada 5 s;
com o `nohup`, suba outra vez.

## Testar

Automático (inclui o login de ponta a ponta com um GitHub falso):

```bash
.venv/bin/python -m pytest -v
```

O mesmo comando roda no GitHub Actions em cada PR e em cada push na `main`
(`.github/workflows/testes.yml`), numa máquina limpa e sem `.env`.

Manual, com o servidor rodando:

```bash
H='-H Accept:application/json,text/event-stream -H Content-Type:application/json'
curl -s -o /dev/null -w "%{http_code}\n" $H -d '{}' http://127.0.0.1:8765/mcp                        # 401: sem token
curl -s -o /dev/null -w "%{http_code}\n" $H -H "Host: evil.example" -d '{}' http://127.0.0.1:8765/mcp  # 421: Host de fora
curl -s http://127.0.0.1:8765/.well-known/oauth-authorization-server                                  # metadados do login
```

Chamar as ferramentas exige login de verdade com o GitHub: o teste é pelo
conector do claude.ai.


## Porta de leitura para o Codex

Duas rotas só de leitura, com autenticação própria (não usam o login do
GitHub): `GET /codex/indice` lista os arquivos que o token pode ler, e
`GET /codex/arquivo?caminho=<arquivo>` devolve um deles. Fora do escopo do
token a resposta é 403; sem token, 401; qualquer método que não seja GET/HEAD,
405. O token de leitura não abre o `/mcp`.

O `503` é problema no servidor, e não no pedido. Se foi o contador de uso, o
log diz (ver [Quando ele trava](#quando-ele-trava)). Se não diz, é o cadastro
de tokens, e o `tokens listar` abaixo também recusa: confira se a pasta
`.dados` está em 700 e o `tokens.json` em 600.

Tokens (o cadastro guarda só o hash, em `.dados/tokens.json`):

```bash
cd ~/palacio-mcp
.venv/bin/python -m palacio_mcp.tokens criar codex --permitir projetos/palacio/contexto.md
.venv/bin/python -m palacio_mcp.tokens listar
.venv/bin/python -m palacio_mcp.tokens revogar codex     # vale na hora, sem reiniciar
```

O `criar` mostra o token uma vez só: copie direto para o Codex, nunca para
chat, arquivo ou print. Para liberar outro arquivo, repita `--permitir`.

### Configuração no Codex (ambiente cloud)

Conferido na documentação em 2026-10-25 (learn.chatgpt.com, "Cloud
environment" e "Internet access"):

- Variáveis de ambiente do ambiente:
  - `PALACIO_CODEX_URL` = `https://meu-pc.<tailnet>.ts.net` (sem `/mcp`);
- O token vai em Settings > Codex Cloud > **Personal vault**, como **network
  secret** `PALACIO_CODEX_TOKEN`, ligado ao ambiente. A tarefa recebe só um
  marcador, e o proxy do Codex troca pelo token real nas requisições HTTPS para
  os domínios liberados, então nem o agente vê o valor. Não use "secret" comum
  (só existe no setup) nem variável de ambiente (o agente veria o token).
- Internet do agente: **On**, lista de domínios **None** com o domínio
  `meu-pc.<tailnet>.ts.net`, e métodos HTTP só `GET`, `HEAD` e `OPTIONS`.
- No repositório em que o Codex trabalha, o cliente `scripts/palacio_codex.py`
  (copie o arquivo se for outro repositório):

  ```bash
  python3 scripts/palacio_codex.py indice
  python3 scripts/palacio_codex.py arquivo projetos/palacio/contexto.md
  ```

### Validação numa tarefa real do Codex

O teste no notebook não prova o acesso pelo Codex. Numa tarefa:

1. `indice` lista só `projetos/palacio/contexto.md`;
2. `arquivo projetos/palacio/contexto.md` devolve o texto;
3. `arquivo eu/mestre.md` sai com "memória não consultada: HTTP 403";
4. depois de `tokens revogar codex` no notebook, `indice` sai com
   "HTTP 401", sem reiniciar o servidor.
