# Plano de Execução — Integração Genérica de Plugins de Vídeo do Kodi (Amazon VOD e Outros)

> **Status:** Planejamento aprovado para execução futura (nenhum código foi alterado ainda).  
> **Escopo:** Permitir configurar, pelo próprio **Stremio Bridge**, a integração de plugins externos de vídeo do Kodi — começando pelo **Amazon VOD (`plugin.video.amazon-test`)** e suportando qualquer outro plugin instalado (Netflix, Disney+, Max, Paramount+, Globoplay, Crunchyroll ou plugins genéricos) — com **aba dedicada no Nimbus**, **listas próprias + listas enriquecidas via TMDb** e **player automático no TMDb Helper**.

---

## 1. Objetivos

1. **Configuração em poucos cliques dentro do Stremio Bridge:**
   - Ativar/desativar integrações em um menu visual (**Integrações / Plugins Kodi**).
   - Detectar automaticamente se o plugin (e dependências como `script.module.inputstreamhelper` / Widevine) está instalado e habilitado.
2. **Aba exclusiva no Nimbus por serviço (ou Hub "Streamings"):**
   - Criar uma aba dedicada (ex.: **Prime Video**) contendo **apenas conteúdo daquele serviço**, mantendo 100% do visual atual (Hero com `clearlogo`, fanart em PT-BR, sinopse, trailers assíncronos rápidos sem congelar, cards `Flix` e episódios 16:9 `FlixScape`).
3. **Integração automática no TMDb Helper:**
   - Gerar e manter automaticamente o arquivo `<servico>.json` em `plugin.video.themoviedb.helper/players/` para reproduzir títulos diretamente no plugin configurado.
4. **Extensibilidade para qualquer plugin Kodi:**
   - Além de perfis prontos (*receitas*), permitir selecionar **qualquer plugin de vídeo (`xbmc.python.pluginsource`)** instalado no Kodi e escolher suas pastas raiz como widgets.
5. **Reversibilidade limpa:**
   - Desativar uma integração remove sua aba/widgets do Nimbus e seu player auxiliar sem afetar os addons Stremio (ex.: FenixFlix, BestCine) nem o layout padrão.

---

## 2. Arquitetura Proposta

```mermaid
flowchart TD
    UI["Menu Visual: Integrações / Plugins Kodi (default.py)"] --> REG["kodi_plugins.py (Perfis prontos + Descoberta JSON-RPC)"]
    REG --> STORE["kodi_integrations.json (addon_data/plugin.video.stremiobridge)"]
    STORE --> WIZ["setup_wizard.py"]
    WIZ --> TMDB["TMDb Helper players/<id>.json"]
    WIZ --> NIMBUS["Nimbus XMLs + cpath_cache.db (Custom3 / Custom4+ / Widgets)"]
    STORE --> PICKER["StreamPicker.xml + action_play (Opcional: Badge do Serviço)"]
    NIMBUS --> TRAILER["service.py + trailer_resolver.py (Trailers assíncronos HLS)"]
```

### Componentes principais

| Arquivo | Papel |
|---|---|
| `resources/lib/kodi_plugins.py` *(novo)* | Catálogo declarativo de perfis prontos (Amazon VOD, Netflix, Disney+, Max, etc.), descoberta via JSON-RPC (`Addons.GetAddons` e `Files.GetDirectory`) e leitura/gravação de `kodi_integrations.json`. |
| `resources/lib/setup_wizard.py` *(extensão)* | Geração de players no TMDb Helper, geração de abas e widgets no Nimbus (`Custom3` nativo e suporte opcional a `Custom4+`), limpeza ao desativar. |
| `default.py` *(extensão)* | Ações do gerenciador visual (`integrations_menu`, `toggle_integration`, `add_custom_plugin`, `pick_plugin_widgets`, `remove_integration`) e integração opcional com `action_play`. |
| `resources/lib/stream_picker.py` *(opcional — Fase 5)* | Suporte a exibir fonte/badge de plugin oficial (ex.: `Prime Video`) junto aos addons Stremio no modal `StreamPicker.xml`. |
| `resources/settings.xml` *(extensão)* | Botão de atalho para abrir o **Gerenciador de Integrações (Plugins Kodi)**. |
| `tests/test_stremio_bridge.py` *(extensão)* | Cobertura de testes para perfis, descoberta, geração de players TMDb, geração de abas/widgets Nimbus e rollback limpo. |

---

## 3. Perfis Prontos (Receitas Declarativas)

Cada serviço conhecido é definido como um dicionário declarativo em `resources/lib/kodi_plugins.py`:

| Perfil | `addon_id` | Provedor TMDb (BR) | Suporte a Player TMDb | Observações |
|---|---|---|---|---|
| **Prime Video (Amazon VOD)** | `plugin.video.amazon-test` | `119` | Sim (busca título/ano/temp/ep + match opcional no DB local) | Requer `inputstream.adaptive` + `inputstreamhelper` (Widevine) + login na conta Amazon BR. |
| **Netflix** | `plugin.video.netflix` | `8` | Sim (busca / play via plugin) | Requer Widevine + login Netflix. |
| **Disney+** | `slyguy.disney.plus` | `337` | Sim (SlyGuy search/play) | Requer repositório SlyGuy + Widevine. |
| **Max** | `slyguy.max` | `1899` | Sim (SlyGuy search/play) | Requer repositório SlyGuy + Widevine. |
| **Paramount+** | `slyguy.paramount.plus` | `531` | Sim (SlyGuy search/play) | Requer repositório SlyGuy + Widevine. |
| **Crunchyroll** | `plugin.video.crunchyroll` / SlyGuy | `283` | Parcial (conforme addon) | Foco em animes/séries. |
| **Plugin Genérico (Qualquer addon)** | *(descoberto via JSON-RPC)* | *(opcional)* | Opcional (manual ou somente pastas nativas) | Descobre pastas raiz via `Files.GetDirectory` e transforma em fileiras da aba. |

### Estratégia de conteúdo dentro da aba do serviço (ex.: aba **Prime Video**)

Combinar **dois tipos de fileiras** oferece o melhor equilíbrio entre fidelidade da conta e beleza visual:

1. **Fileiras nativas do plugin (topo da aba):**
   - Ex.: *Minha Lista (Watchlist)* e *Continuar Assistindo* diretamente do `plugin.video.amazon-test`.
   - **Vantagem:** sincroniza com a conta real e dá play pelo ID exato (ASIN) do Prime Video.
2. **Fileiras enriquecidas via TMDb filtradas pelo provedor (`with_watch_providers=119&watch_region=BR`):**
   - Ex.: *Prime Video • Filmes em Alta*, *Prime Video • Séries em Alta*, *Prime Video • Lançamentos*.
   - **Vantagem:** 100% dos cards possuem `clearlogo`, fanart widescreen em PT-BR, sinopse completa, trailers assíncronos rápidos e episódios 16:9 (`FlixScape`).

---

## 4. Fases de Execução

### Fase 1 — Registro de Perfis, Descoberta e Persistência (`kodi_plugins.py`)
- Criar `resources/lib/kodi_plugins.py` com:
  - Estrutura de dados `PLUGIN_PROFILES` (começando por **Amazon VOD** + principais streamings BR).
  - Persistência atômica em `addon_data/plugin.video.stremiobridge/kodi_integrations.json`:
    ```json
    {
      "integrations": [
        {
          "id": "amazon_vod",
          "label": "Prime Video",
          "addon_id": "plugin.video.amazon-test",
          "enabled": true,
          "tab_mode": "dedicated",
          "tmdb_provider_id": "119",
          "tmdb_region": "BR",
          "include_tmdb_rows": true,
          "native_widgets": [
            {"label": "Prime Video • Minha Lista", "path": "plugin://plugin.video.amazon-test/?mode=...", "type": "WidgetListPoster"}
          ],
          "create_tmdb_player": true,
          "show_in_picker": false
        }
      ]
    }
    ```
  - Descoberta via JSON-RPC do Kodi:
    - `list_installed_video_plugins()` (`Addons.GetAddons` filtrando `xbmc.python.pluginsource` de vídeo).
    - `inspect_plugin_folders(addon_id)` (`Files.GetDirectory` em `plugin://<addon_id>/`) para o usuário escolher quais pastas nativas viram fileiras.
    - `check_plugin_status(addon_id)` (instalado, habilitado, dependências como `script.module.inputstreamhelper`).

### Fase 2 — Geração Automática de Players no TMDb Helper
- Estender `setup_wizard.py` com `configure_external_tmdb_players(userdata_dir, integrations)`:
  - Para cada integração ativa com `create_tmdb_player=true`, escrever `<id>.json` em `addon_data/plugin.video.themoviedb.helper/players/` (marcando com `"_managed_by": "plugin.video.stremiobridge"` ou prefixo `sb_ext_<id>.json` para não sobrescrever arquivos manuais do usuário).
  - Para **Amazon VOD (`sb_ext_amazon_vod.json`)**:
    - Configurar ações `play_movie` e `play_episode` apontando para `plugin.video.amazon-test` (busca direta por título/ano/temporada/episódio ou rota oficial suportada pela versão instalada).
  - Ao desativar ou remover uma integração, remover apenas os arquivos `sb_ext_<id>.json` gerenciados pelo Stremio Bridge.
  - Garantir que `stremiobridge.json` continue como player padrão geral, enquanto títulos abertos a partir da aba dedicada do serviço possam usar `player=sb_ext_<id>.json` direto na URL do widget TMDb (`&player=sb_ext_amazon_vod.json`) — assim **clicar na aba Prime Video já abre direto no Amazon VOD** sem afetar a Home!

### Fase 3 — Abas e Widgets Dinâmicos no Nimbus (`Custom3` + Suporte a Múltiplos Plugins)
- **Etapa 3A (1 serviço principal ou Hub "Streamings" usando `Custom3` nativo):**
  - Usar o slot já existente no Nimbus: `script-nimbus-main_menu_custom3.xml`, `script-nimbus-widget_custom3.xml`, `homemenunocustom3button=false`, `MenuCustom3Label=<Nome>`.
  - Atualizar `build_nimbus_cpaths()`, `_build_nimbus_xml_files()`, `configure_nimbus_cpaths_db()` e `apply_nimbus_card_views()` em `setup_wizard.py` para gerenciar `custom3.main_menu` e `custom3.widget.1..N` dinamicamente (limpando linhas antigas ao desativar).
- **Etapa 3B (Múltiplas abas dedicadas simultâneas — ex.: `Prime Video` + `Disney+` + `Netflix`):**
  - Estender o gerador XML para suportar múltiplos serviços de duas formas configuráveis:
    - **Modo Hub Unificado (`Custom3` = "Streamings"):** 1 aba adicional contendo fileiras de todos os plugins ativos (zero modificação nos arquivos core `Home.xml` / `Includes_Home.xml` do Nimbus).
    - **Modo Abas Individuais (`Custom3`, `Custom4`, `Custom5`...):** injetar blocos adicionais no menu lateral e container de widgets do Nimbus de forma idempotente (com marcadores XML `<!-- stremiobridge:ext_tabs:start/end -->` para remoção limpa).
- Garantir que `skin.forcedview.movies/tvshows/seasons = Flix` e `episodes = FlixScape` continuem funcionando também dentro das pastas dos plugins integrados.

### Fase 4 — Interface Visual de Configuração no `Stremio Bridge`
- Adicionar item **Integrações (Prime Video / Plugins Kodi)** no menu principal de **Add-ons** (`action=integrations_menu`) e atalho em `resources/settings.xml`:
  - **Adicionar serviço pronto:** lista visual com logo + status (*Instalado*, *Não instalado*, *Ativo*) para *Amazon Prime Video*, *Netflix*, *Disney+*, *Max*, *Paramount+*, *Crunchyroll*.
  - **Adicionar qualquer outro plugin instalado:** lista todos os addons de vídeo do Kodi → abre checklist das pastas raiz descobertas → permite dar um nome à aba e opcionalmente vincular um provedor TMDb.
  - **Configurar integração existente:**
    - Alternar ativar/desativar.
    - Escolher pastas nativas que aparecem como fileiras.
    - Ativar/desativar fileiras enriquecidas via TMDb (`clearlogo` + trailers).
    - Escolher modo de exibição (*Aba exclusiva* vs. *Hub Streamings*).
    - Aplicar alterações imediatamente chamando `setup_wizard.refresh_nimbus_widgets(reload_skin=True)`.

### Fase 5 — Integração Híbrida no `StreamPicker` e Seleção Automática *(Opcional)*
- Quando `show_in_picker=true` em uma integração ativa (ex.: **Prime Video**):
  - Consultar disponibilidade local (ex.: cache SQLite do `plugin.video.amazon-test` ou `watch/providers` do TMDb para o IMDb/TMDb ID atual).
  - Se disponível no serviço oficial, injetar uma opção no topo da lista do `StreamPicker.xml` com **badge próprio** (`Prime Video (1)`) ao lado de `FenixFlix` e `BestCine`.
  - Ao escolher a fonte oficial, delegar a reprodução via `PlayMedia(plugin://plugin.video.amazon-test/...)` / player TMDb.
  - Permitir escolher o serviço oficial como `preferred_addon` na **Seleção Automática**, com fallback automático para os addons Stremio quando o título não existir no catálogo do serviço.

### Fase 6 — Testes e Validação Real no Kodi 21.3
- **Testes unitários (`tests/test_stremio_bridge.py`):**
  - Validação dos perfis prontos e descoberta de plugins genéricos (mock JSON-RPC).
  - Validação da geração e remoção de `sb_ext_<id>.json` em `themoviedb.helper/players/`.
  - Validação da geração de `script-nimbus-main_menu_custom3.xml`, `script-nimbus-widget_custom3.xml` e `cpath_cache.db` com limpeza ao desativar.
  - Validação de que a ausência de integrações mantém exatamente o comportamento atual (regressão zero).
- **Teste ao vivo no Kodi 21.3:**
  - Ativar integração **Amazon VOD**, validar criação da aba **Prime Video**, confirmar carregamento de fileiras, trailers assíncronos sem travamento, abertura do player e rollback limpo ao desativar.

---

## 5. Requisitos, Limitações e Riscos Conhecidos

| Item | Detalhe / Mitigação |
|---|---|
| **Widevine DRM no Windows** | O Amazon VOD / Netflix / Disney+ exigem `script.module.inputstreamhelper` + Widevine CDM. Em PC/Windows (L3 por software), a resolução oficial costuma ser limitada a **720p/1080p SDR** (4K HDR exige L1 de hardware). |
| **Autenticação do usuário** | O `Stremio Bridge` **não** gerencia senhas de terceiros; o login continua sendo feito diretamente dentro do addon oficial (`plugin.video.amazon-test`, etc.). |
| **Qualidade de metadados em pastas nativas** | Pastas nativas de alguns plugins não preenchem `clearlogo` nem `ListItem.Trailer`. A mitigação é oferecer fileiras via TMDb filtradas pelo provedor (`provider=119` BR) junto às pastas nativas (*Minha Lista* / *Continuar Assistindo*). |
| **Plugins genéricos sem suporte a busca via URL** | Plugins que não expõem rota de busca/play por parâmetros funcionam normalmente via **abas e widgets nativos**, ficando de fora apenas da geração automática de player TMDb / badge no `StreamPicker`. |
| **Atualizações do Nimbus** | Qualquer patch extra de abas além de `Custom3` deve ser idempotente (com marcadores claros) e reaplicável automaticamente pelo `service.py` / `setup_wizard.py`. |

---

## 6. Critérios de Pronto (Quando For Implementar)

- [ ] Ativar **Amazon VOD** no menu do Stremio Bridge cria a aba **Prime Video** no Nimbus e gera o player no TMDb Helper em 1 passo.
- [ ] Clicar em um título nas fileiras da aba **Prime Video** reproduz diretamente no `plugin.video.amazon-test` sem alterar o player padrão da Home (`Stremio Bridge`).
- [ ] Trailers assíncronos e visual `Flix` / `FlixScape` funcionam na nova aba com 0 travamentos.
- [ ] É possível integrar **outro plugin de vídeo instalado** escolhendo suas pastas raiz pelo mesmo fluxo.
- [ ] Desativar a integração remove a aba e o player auxiliar de forma limpa, mantendo FenixFlix, BestCine e configurações do usuário intactos.
- [ ] Todos os testes unitários e o teste ao vivo no Kodi 21.3 passam com 0 erros no `kodi.log`.
