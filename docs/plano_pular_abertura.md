# Plano de Execução — Pular Abertura (Skip Intro / Recap / Créditos)

> **Status:** Planejamento para execução futura (nenhum arquivo de código foi alterado).  
> **Escopo:** Implementar detecção e salto de **Abertura (`intro`)**, **Resumo (`recap`)** e **Créditos/Próximo Episódio (`outro`)** durante a reprodução no `plugin.video.stremiobridge`, com botão flutuante estilo Netflix/Prime e opção de pulo automático.

---

## 1. Objetivos

1. **Zero atraso na reprodução:** consulta assíncrona em segundo plano logo após `onAVStarted()` (nunca atrasa a abertura do vídeo).
2. **Alta cobertura de séries e animes sem precisar de chave de API:** combinar **3 fontes** em cascata (capítulos embutidos no arquivo → **IntroDB** → **TheIntroDB v4**).
3. **Experiência limpa na tela cheia (`fullscreenvideo`):**
   - Botão flutuante discreto no canto inferior direito (longe das legendas), no mesmo padrão visual do [StreamPicker.xml](../resources/skins/Default/1080i/StreamPicker.xml).
   - Funciona com **controle remoto / teclado (`Enter` para pular, `Voltar` para dispensar)** e **mouse**.
4. **Configurável pelo usuário:**
   - Modo **Botão na tela (Recomendado)**, **Automático** (pula sozinho com aviso discreto) ou **Desativado**.
   - Toggles independentes para *Abertura*, *Resumo* e *Créditos / Próximo Episódio*.

---

## 2. Arquitetura Proposta

```mermaid
flowchart TD
    PLAY["onAVStarted() em service.py"] --> BG["Thread daemon: intro_skipper.fetch_segments()"]
    BG --> CACHE["Cache em disco: intro_cache.json (TTL 30 dias)"]
    CACHE -- "miss" --> F1["1. Capítulos do arquivo (MKV/MP4 via Kodi)"]
    F1 -- "não encontrado" --> F2["2. IntroDB API (api.introdb.app/segments)"]
    F2 -- "não encontrado" --> F3["3. TheIntroDB v4 (api.theintrodb.org/v4/media)"]
    F1 & F2 & F3 --> SAVE["Salva segmentos validados em memória + cache"]
    SAVE --> POLL["service.py poll() monitora player.getTime()"]
    POLL -- "dentro de [start_sec, end_sec]" --> MODE{"Modo configurado?"}
    MODE -- "Automático" --> AUTO["player.seekTime(end_sec) + Toast discreto"]
    MODE -- "Botão na tela" --> OVERLAY["SkipOverlay.xml (Pular Abertura ⏭)"]
    OVERLAY -- "Enter / Clique" --> SEEK["player.seekTime(end_sec) + fecha overlay"]
    OVERLAY -- "Voltar / Saiu do intervalo" --> DISMISS["Fecha overlay (marca segmento como dispensado)"]
```

### Arquivos envolvidos

| Arquivo | Papel |
|---|---|
| `resources/lib/intro_skipper.py` *(novo)* | Cliente assíncrono para **IntroDB** + **TheIntroDB v4**, detector de capítulos embutidos, validação de intervalos/confiança e cache em disco (`intro_cache.json`). |
| `resources/skins/Default/1080i/SkipOverlay.xml` *(novo)* | Overlay leve em estilo pill translúcida (`Pular Abertura`, `Pular Resumo`, `Próximo Episódio`) posicionado acima da área de legendas no canto inferior direito. |
| `resources/lib/skip_overlay.py` *(novo)* | Controlador `WindowXMLDialog` do botão flutuante, tratando `Enter`/clique (pula), `Back` (dispensa sem parar o vídeo), fechamento automático ao sair do intervalo ou ao abrir o OSD do player. |
| `service.py` *(extensão)* | Integração em `_PlaybackTracker`: dispara busca em background no `onAVStarted()`, monitora `getTime()` no loop `poll()`, controla estado `handled_segments` por sessão e encerra overlay no `_flush_stop()`. |
| `resources/settings.xml` *(extensão)* | Grupo **Pular Abertura / Créditos** na aba *Reprodução* (modo, tipos de segmento, confiança mínima, margem de segurança em segundos). |
| `tests/test_stremio_bridge.py` *(extensão)* | Testes unitários de parsing das APIs, detecção de capítulos, cache, validações de segurança e integridade do `SkipOverlay.xml`. |

---

## 3. Fontes de Timestamps (Cascata de 3 Níveis)

| Prioridade | Fonte | Endpoint / Mecanismo | Vantagens |
|---|---|---|---|
| **1ª** | **Capítulos do próprio vídeo (MKV/MP4)** | `JSON-RPC Player.GetProperties` / `Player.ChapterName` (regex: `intro`, `opening`, `op\b`, `abertura`, `recap`, `resumo`, `credits`, `ending`, `ed\b`, `créditos`) | Instantâneo (0ms), funciona offline e tem precisão exata para aquele arquivo específico. |
| **2ª** | **IntroDB** | `GET https://api.introdb.app/segments?imdb_id={imdb}&season={s}&episode={e}` | Gratuito, sem API key, retorna `intro`, `recap`, `outro`, `post_credits` com `start_sec`, `end_sec` e `confidence`. |
| **3ª** | **TheIntroDB v4** *(fallback)* | `GET https://api.theintrodb.org/v4/media?imdb_id={imdb}&season={s}&episode={e}&duration_ms={dur_ms}` | Gratuito, sem API key, aceita `duration_ms` para casar melhor com cortes/durações diferentes do episódio. |

### Regras de validação e segurança (evitar pulos errados)
- Descartar qualquer segmento onde:
  - `end_sec - start_sec < 4s` (curto demais) ou `end_sec - start_sec > 240s` (suspeito de erro).
  - `end_sec >= total_time - 5s` (no caso de `intro`/`recap`, para não pular para o fim do episódio).
  - `confidence` informada pela API seja menor que o limite configurado (padrão `0.5`).
- Aplicar **margem de segurança configurável** (padrão `-0.5s` no destino: `target = max(start_sec, end_sec - 0.5)`) para nunca cortar a primeira palavra da cena seguinte.
- Manter um conjunto `handled_segments` por reprodução: se o usuário já pulou ou dispensou a abertura e depois rebobinou manualmente para revê-la, o botão **não** reaparece.

---

## 4. Fases de Execução

### Fase 1 — Motor de Busca e Cache (`resources/lib/intro_skipper.py`)
- Implementar:
  - `fetch_introdb(imdb_id, season, episode, timeout=4)` → normaliza resposta de `api.introdb.app/segments`.
  - `fetch_theintrodb(imdb_id, season, episode, duration_ms=0, timeout=4)` → normaliza resposta de `api.theintrodb.org/v4/media`.
  - `detect_chapter_segments(chapters, total_time)` → identifica intervalos por nome de capítulo (PT-BR/EN/Anime).
  - `normalize_and_validate_segments(raw_segments, total_time, min_confidence=0.5)` → retorna lista ordenada `[{"kind": "recap"|"intro"|"outro", "start": float, "end": float, "source": str, "confidence": float}]`.
  - Cache persistente em `addon_data/plugin.video.stremiobridge/intro_cache.json` (TTL 30 dias, limite de 300 entradas com limpeza LRU, incluindo cache negativo curto de 24h quando o episódio não tem dados).

### Fase 2 — Overlay Flutuante (`SkipOverlay.xml` + `resources/lib/skip_overlay.py`)
- Criar `resources/skins/Default/1080i/SkipOverlay.xml` reutilizando as texturas leves já existentes em `resources/skins/Default/media/` (`pill.png`, `white.png`):
  - Posição: canto inferior direito (`left=1520, top=860, width=340, height=76`) — acima da linha padrão de legendas e sem poluir a imagem.
  - Visual: pill escura translúcida (`E6111620`), borda/destaque ciano (`FF4FC3F7`), rótulo dinâmico (`Pular Abertura  ⏭`, `Pular Resumo  ⏭`, `Próximo Episódio  ⏭`) e legenda sutil de atalho (`Enter pular • Voltar ocultar`).
  - Animação suave `fade` + `slide` (`180ms` entrada, `140ms` saída).
- Criar `resources/lib/skip_overlay.py`:
  - `SkipOverlayDialog(xbmcgui.WindowXMLDialog)`:
    - Botão clicável (`id=100`) focado por padrão (`<defaultcontrol>100</defaultcontrol>`).
    - `onClick(100)` → executa callback `on_skip()` e fecha imediatamente.
    - `onAction(ACTION_NAV_BACK / ACTION_PREVIOUS_MENU)` → marca `dismissed=True` e fecha **sem** parar o vídeo.
    - `onAction(ACTION_PAUSE / ACTION_PLAYER_PLAY / VOLUME / MUTE)` → repassa a ação ao player (ou fecha o overlay se o usuário abrir o OSD/seekbar) para nunca atrapalhar os controles do Kodi.
    - Monitor interno (ou fechamento comandado pelo `service.py`) que fecha automaticamente o overlay assim que `player.getTime() > end_sec`, `Window.IsVisible(videoosd)` ou o vídeo parar.

### Fase 3 — Integração no `_PlaybackTracker` (`service.py`)
- No `onAVStarted()`:
  - Se `active_item` for episódio (`media_type == "series"` com `imdb`, `season`, `episode`) — ou filme quando `outro`/`post_credits` estiver ativo — e a funcionalidade estiver habilitada:
    - Disparar thread daemon para carregar `self._skip_segments` via `intro_skipper.get_segments(...)`.
    - Zerar `self._handled_skip_kinds = set()` e fechar qualquer overlay anterior.
- No loop `poll()`:
  - Quando `is_playing` e `self._skip_segments` estiver preenchido:
    - Usar intervalo de polling de **`0.5s`** enquanto estiver nos primeiros minutos do episódio (ou próximo de um segmento), garantindo resposta rápida sem pesar na CPU.
    - Verificar se `now_pos = self.getTime()` está dentro de `[seg["start"], seg["end"] - 1.5]` para um segmento habilitado e ainda não tratado:
      - **Modo `auto`:** chama `self.seekTime(max(seg["start"], seg["end"] - safety_margin))`, registra em `_handled_skip_kinds` e exibe toast discreto (`Abertura pulada`).
      - **Modo `button`:** só exibe `SkipOverlay` se `Window.IsActive(fullscreenvideo)` e `!Window.IsVisible(videoosd)` (não sobrepõe o menu do player).
      - **Segmento `outro` (créditos finais):** pode acionar o botão **`Próximo Episódio ⏭`**, reutilizando diretamente o `stremio.find_next_episode(...)` já implementado na v1.6.0!
- No `_flush_stop()`:
  - Garantir fechamento imediato do `SkipOverlay` e limpeza de `_skip_segments`.

### Fase 4 — Configurações no Addon (`resources/settings.xml`)
Adicionar um grupo **Pular Abertura e Créditos** na categoria `playback`:
- `skip_intro_mode`: `button` (*Mostrar botão "Pular Abertura"* — padrão), `auto` (*Pular automaticamente*), `off` (*Desativado*).
- `skip_recap_enabled`: `true` (*Detectar e pular Resumo / "Anteriormente"*).
- `skip_credits_next_ep`: `true` (*Botão "Próximo Episódio" ao iniciar os créditos*).
- `skip_intro_safety_ms`: slider `0` a `2000` ms (padrão `500` ms antes do fim da abertura).
- `skip_intro_min_confidence`: `0.5` (oculto ou avançado).

### Fase 5 — Testes Unitários e Validação Ao Vivo no Kodi 21.3
- **Testes unitários (`tests/test_stremio_bridge.py`):**
  - Parsing de resposta do **IntroDB** e fallback para **TheIntroDB v4** quando IntroDB retorna `null`/404/timeout.
  - Detecção por capítulos embutidos (`Opening`, `Intro`, `Abertura`, `Credits`).
  - Rejeição de segmentos inválidos (`end <= start`, confiança baixa, duração fora do limite).
  - Persistência e expiração do `intro_cache.json`.
  - Validação estrutural do `SkipOverlay.xml` (parse XML + IDs de controle obrigatórios).
- **Teste ao vivo no Kodi 21.3:**
  - Reproduzir um episódio real com abertura cadastrada no IntroDB (ex.: *Game of Thrones* `tt0944947` S01E01 ou série popular do catálogo).
  - Verificar que o botão `Pular Abertura` aparece no segundo exato sem travar a reprodução, que `Enter` pula para o fim da abertura com margem de segurança e fecha o overlay, e que `Voltar` oculta o botão sem parar o episódio.
  - Auditar `kodi.log`: 0 erros Python, 0 erros XML de skin, saída limpa.

---

## 5. Limitações e Pontos de Atenção

| Ponto | Detalhe / Mitigação |
|---|---|
| **Diferença de versão/corte entre releases** | Versões dubladas/WEB-DL/Blu-ray às vezes diferem 2–5 segundos da versão catalogada no IntroDB. Mitigação: priorizar capítulos embutidos no arquivo quando existirem, passar `duration_ms` ao TheIntroDB v4 e aplicar margem de segurança `-0.5s`. |
| **Episódios muito novos ou pouco populares** | Podem ainda não ter timestamps no IntroDB/TheIntroDB. Mitigação: falha silenciosa com cache negativo curto (24h) — nunca trava nem mostra erro ao usuário. |
| **Conflito de foco com OSD do player** | Se o usuário abrir o OSD (pausar/trocar legenda/áudio) durante a abertura, o overlay fecha automaticamente e não rouba o foco do OSD. |
| **Tempo de seek em streams HTTP lentos** | Em servidores HTTP lentos, `seekTime()` pode levar 1–3s para rebufferizar; exibir toast discreto (`Pulando abertura...`) dá feedback visual imediato. |

---

## 6. Critérios de Pronto (Quando For Implementar)

- [ ] Consulta assíncrona em segundo plano no `onAVStarted()` sem adicionar 0ms de atraso ao início do episódio.
- [ ] Cascata funcional: Capítulos do vídeo → **IntroDB** → **TheIntroDB v4**, com cache em disco `intro_cache.json`.
- [ ] `SkipOverlay.xml` exibido em tela cheia no canto inferior direito no intervalo da abertura, sem sobrepor legendas nem o OSD.
- [ ] `Enter` / clique pula para `end_sec - margem` e fecha o botão; `Voltar` dispensa sem interromper o vídeo.
- [ ] Modo automático (`auto`) pula a abertura sozinho com aviso discreto.
- [ ] Segmento `outro` (créditos) integra com o botão **Próximo Episódio** já existente.
- [ ] Testes unitários + validação ao vivo no Kodi 21.3 passando com 0 erros no `kodi.log`.
