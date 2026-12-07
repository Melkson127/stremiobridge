# Plano de Melhoria — Conexão com Conta Stremio (Facebook, QR Code / Link Code e AuthKey)

> **Status:** Planejamento para execução futura (nenhum arquivo de código foi alterado).  
> **Problema atual:** Hoje `stremio_login_and_sync()` em [`resources/lib/stremio.py`](../resources/lib/stremio.py#L811-L837) aceita apenas `email` e `password` via `POST https://api.strem.io/api/login`, impedindo o login de contas criadas com **Facebook** (ou Google/Apple) e exigindo digitação de credenciais no controle remoto da TV. Além disso, o `authKey` não é persistido após o login.

---

## 1. Objetivos

1. **Suporte nativo a contas Facebook (e Google/Apple):** permitir autenticação sem senha no Kodi usando o fluxo oficial de pareamento do Stremio (`link.stremio.com`), o mesmo usado nas Smart TVs.
2. **Experiência ideal para TV / Controle Remoto:** exibir na tela do Kodi um **QR Code** e um **código curto de 4 caracteres** (ex.: `58NN`) + URL curta (`https://link.stremio.com/58NN`), permitindo concluir o login pelo celular ou PC onde o Facebook já está logado.
3. **Persistência de sessão (`authKey`):** salvar `stremio_auth_key` nas configurações do addon para que re-sincronizações futuras (`addonCollectionGet`) funcionem com **1 clique**, sem precisar logar novamente.
4. **Alternativa avançada (`authKey` manual) + retrocompatibilidade:** manter o login tradicional por e-mail/senha e adicionar opção de colar uma `authKey` diretamente.
5. **Gestão clara da conta:** mostrar status da conta conectada (e-mail/usuário vinculado) e oferecer ação para **Desconectar conta**.

---

## 2. Arquitetura e Fluxos de Autenticação

### Fluxo Principal — Pareamento via Código / QR Code (`link.stremio.com`)

```mermaid
sequenceDiagram
    participant Kodi as Stremio Bridge (Kodi)
    participant LinkAPI as link.stremio.com/api/v2
    participant Browser as Celular / PC (Facebook Login)
    participant StremioAPI as api.strem.io/api

    Kodi->>LinkAPI: GET /create?type=Create
    LinkAPI-->>Kodi: { code: "58NN", link: "https://link.stremio.com/58NN", qrcode: "..." }
    Kodi->>Kodi: Exibe diálogo com QR Code + Código "58NN"
    Browser->>LinkAPI: Usuário acessa link, faz login com Facebook e autoriza
    loop Polling a cada 2-3s (até 180s ou Cancelar)
        Kodi->>LinkAPI: GET /read?type=Read&code=58NN
        alt Ainda pendente
            LinkAPI-->>Kodi: { error: { code: 101, message: "Invalid or expired token" } }
        else Autorizado
            LinkAPI-->>Kodi: { result: { authKey: "...", user: { email: "..." } } }
        end
    end
    Kodi->>Kodi: Salva stremio_auth_key e stremio_user_email
    Kodi->>StremioAPI: POST /addonCollectionGet { authKey, update: true }
    StremioAPI-->>Kodi: Lista de addons (transportUrl) -> synced_addons_json
```

### Detalhes técnicos dos endpoints verificados

1. **Criar código de pareamento:**
   - `GET https://link.stremio.com/api/v2/create?type=Create`
   - Resposta:
     ```json
     {
       "result": {
         "success": true,
         "code": "58NN",
         "link": "https://link.stremio.com/58NN",
         "qrcode": "https://link.stremio.com/qr?data=https%3A%2F%2Flink.stremio.com%2F58NN"
       }
     }
     ```
2. **Consultar autorização (polling):**
   - `GET https://link.stremio.com/api/v2/read?type=Read&code=<CODE>`
   - Enquanto não autorizado: retorna `{"error": {"code": 101, "message": "Invalid or expired token"}}` — deve ser tratado como estado **pendente** (não erro fatal) durante o polling.
   - Quando autorizado: retorna `result.authKey` (e dados do usuário, quando presentes).
3. **Sincronizar addons usando `authKey` (independente do método de login):**
   - `POST https://api.strem.io/api/addonCollectionGet`
   - Payload: `{"type": "AddonCollectionGet", "authKey": "<AUTH_KEY>", "update": true}`

---

## 3. Etapas de Implementação

### Etapa 1 — Refatorar camada de API em `resources/lib/stremio.py`
Separar autenticação de sincronização de addons, mantendo `stremio_login_and_sync()` como wrapper compatível:

- `stremio_login(email, password, timeout=15)` → autentica em `/login` e retorna `(auth_key, user_info)`.
- `stremio_create_link_code(timeout=15)` → chama `link.stremio.com/api/v2/create?type=Create` e retorna `{code, link, qrcode}`.
- `stremio_read_link_code(code, timeout=10)` → chama `link.stremio.com/api/v2/read?type=Read&code=...`; retorna `None` se pendente (`error.code == 101`) ou `{authKey, user}` se autorizado.
- `stremio_get_addons(auth_key, timeout=15)` → chama `POST /addonCollectionGet` usando apenas `auth_key` e retorna lista de `transportUrl` HTTP/HTTPS.
- `stremio_get_user(auth_key, timeout=15)` *(opcional/validação)* → valida se a `authKey` ainda está ativa e obtém e-mail/nome para exibição.
- Manter `stremio_login_and_sync(email, password, timeout=15)` chamando `stremio_login` + `stremio_get_addons` para não quebrar chamadas existentes.

### Etapa 2 — Atualizar configurações em `resources/settings.xml`
Reorganizar o grupo **"Conta Stremio (Sincronização)"**:

| Setting ID | Tipo | Papel |
|---|---|---|
| `stremio_auth_key` | `string` (`hidden=true`, `visible=false` ou somente leitura) | Armazena o token de sessão persistente (Facebook, Link Code, E-mail ou manual). |
| `stremio_connected_account` | `string` (oculta / informativa) | E-mail ou rótulo da conta conectada no momento. |
| `link_stremio_btn` | `action` | **Conectar via Código / QR Code (Facebook, Google, E-mail)** → `RunPlugin(...?action=link_stremio)` |
| `paste_authkey_btn` | `action` | **Conectar via AuthKey manual** → `RunPlugin(...?action=set_stremio_authkey)` |
| `stremio_email` / `stremio_password` | `string` | Mantidos como método alternativo (E-mail e Senha). |
| `sync_stremio_btn` | `action` | **Sincronizar addons agora** (usa `stremio_auth_key` se existir; senão tenta login por e-mail/senha ou abre escolha de método). |
| `disconnect_stremio_btn` | `action` | **Desconectar conta Stremio** (limpa `stremio_auth_key`, `stremio_connected_account` e opcionalmente senha). |

### Etapa 3 — Tela de Pareamento (QR Code + Código) no Kodi
Criar uma experiência visual clara para TV/Desktop:

- **Opção recomendada (`WindowXMLDialog`):**
  - Novo arquivo `resources/skins/Default/1080i/LinkAccountDialog.xml` + controlador Python `resources/lib/link_dialog.py`.
  - Exibe:
    - Imagem do QR Code carregada direto de `qrcode` (Kodi suporta URLs HTTP/HTTPS em controles `<image>`).
    - Código grande em destaque (ex.: **`58NN`**) e URL **`link.stremio.com/58NN`**.
    - Instrução curta: *"1. Escaneie o QR Code ou acesse link.stremio.com no celular/PC • 2. Entre com Facebook, Google ou E-mail • 3. Aguarde a confirmação automática"*.
    - Barra/texto de status ("Aguardando autorização… 02:55") e botão **Cancelar**.
  - Thread em background faz polling a cada 2,5s; ao receber `authKey`, fecha o diálogo automaticamente e dispara a sincronização.
- **Fallback leve (se preferir sem XML inicialmente):** `xbmcgui.DialogProgress()` exibindo código e URL + polling em loop.

### Etapa 4 — Atualizar ações em `default.py`
1. **Menu unificado no Gerenciador de Addons (`manage_addons`) e na ação `sync_stremio_prompt`:**
   - Se já houver `stremio_auth_key` salvo:
     - Exibir no item: *"Sincronizar Addons da Conta Stremio (Conectado)"* e permitir sincronizar direto ou abrir opções (*Sincronizar agora*, *Reconectar outra conta*, *Desconectar*).
   - Se não houver `stremio_auth_key`:
     - Abrir `Dialog().select("Conectar conta Stremio", [...])` com 3 opções:
       1. **Código / QR Code no navegador (Recomendado — Facebook / Google / E-mail)**
       2. **E-mail e Senha do Stremio**
       3. **Colar AuthKey manualmente**
2. **Tratamento de token expirado:**
   - Se `addonCollectionGet` falhar por autenticação inválida, limpar `stremio_auth_key` e oferecer reconexão imediata.
3. **Atualização automática do Nimbus:**
   - Manter o comportamento atual após sincronizar: atualizar `synced_addons_json`, invalidar cache de manifestos (`watch_history.invalidate_manifest_cache`), chamar `_setup_wizard().refresh_nimbus_widgets(reload_skin=True)` e `Container.Refresh`.

### Etapa 5 — Testes Automatizados (`tests/test_stremio_bridge.py`)
Adicionar testes unitários com mocks de `_http_json` cobrindo:
- `stremio_create_link_code` retorna `code`, `link` e `qrcode`.
- `stremio_read_link_code` trata `error.code == 101` como pendente (`None`) e retorna `authKey` quando autorizado.
- `stremio_get_addons` funciona somente com `authKey` e filtra apenas URLs `http://` / `https://`.
- `stremio_login_and_sync` continua funcionando normalmente para e-mail/senha.

---

## 4. Resumo dos Arquivos Envolvidos

| Arquivo | Tipo de mudança |
|---|---|
| [`resources/lib/stremio.py`](../resources/lib/stremio.py) | Adicionar funções de Link Code, `stremio_get_addons(auth_key)` e `stremio_login`. |
| [`resources/settings.xml`](../resources/settings.xml) | Adicionar `stremio_auth_key`, botões de Link Code, AuthKey manual e Desconectar. |
| `resources/skins/Default/1080i/LinkAccountDialog.xml` *(novo)* | Diálogo visual com QR Code, código de 4 dígitos e botão Cancelar. |
| `resources/lib/link_dialog.py` *(novo)* | Controlador `WindowXMLDialog` com polling assíncrono em `link.stremio.com`. |
| [`default.py`](../default.py) | Novas rotas (`link_stremio`, `set_stremio_authkey`, `disconnect_stremio`) e menu de conexão em `action_sync_stremio`. |
| [`tests/test_stremio_bridge.py`](../tests/test_stremio_bridge.py) | Testes unitários dos novos fluxos de autenticação. |
