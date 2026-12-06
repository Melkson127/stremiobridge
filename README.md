# Stremio Bridge (`plugin.video.stremiobridge`)

Plugin nativo para **Kodi 21 (Omega)** que integra addons do protocolo Stremio (streams HTTP/HTTPS e legendas) diretamente na interface padrão do Kodi, sem criar janelas customizadas.

Na primeira execução, o plugin também pode instalar automaticamente a skin **Nimbus** (`skin.nimbus` + `script.nimbus.helper`) e deixar o **TheMovieDb Helper** configurado em **Português (Brasil)** com os widgets na Home.

## Recursos

- **Protocolo Stremio nativo (HTTP/JSON):**
  - Lê `/manifest.json`, `/catalog/...`, `/meta/...`, `/stream/...` e `/subtitles/...`.
  - Suporta múltiplas URLs `manifest.json` nas configurações ou sincronização via conta Stremio (`api.strem.io`).
  - Repassa `proxyHeaders.request` (como `User-Agent` e `Referer`) para o player do Kodi e anexa legendas (`.srt`/`.vtt`) via `ListItem.setSubtitles`.
- **Integração com TMDb Helper:**
  - Grava automaticamente o player `stremiobridge.json` em `userdata/addon_data/plugin.video.themoviedb.helper/players/`.
  - Configura `language` em **Português (Brasil)** e define o **Stremio Bridge** como player padrão para filmes e episódios.
- **Autoconfiguração da Skin Nimbus:**
  - Baixa e instala `repository.ivarbrandt`, `script.nimbus.helper` e `skin.nimbus` se ainda não estiverem presentes.
  - Configura os menus **Filmes** e **Séries** com widgets do TMDb Helper na Home.

## Estrutura do Projeto

```text
plugin.video.stremiobridge/
├── addon.xml
├── default.py
├── service.py
├── README.md
├── resources/
│   ├── settings.xml
│   └── lib/
│       ├── setup_wizard.py
│       └── stremio.py
└── tests/
    └── test_stremio_bridge.py
```

## Testes Locais (sem precisar do Kodi instalado)

Os testes unitários simulam um servidor HTTP do protocolo Stremio localmente e usam *mocks* para os módulos internos do Kodi (`xbmc`, `xbmcaddon`, `xbmcgui`, `xbmcplugin`, `xbmcvfs`):

```powershell
python -m unittest discover -s tests -v
```

## Empacotamento e Instalação no Kodi

1. Compacte a pasta `plugin.video.stremiobridge` em um arquivo `plugin.video.stremiobridge.zip` (contendo a pasta raiz `plugin.video.stremiobridge/`).
2. No Kodi, habilite **Fontes desconhecidas** em **Ajustes > Sistema > Add-ons**.
3. Vá em **Add-ons > Instalar a partir de arquivo zip** e selecione `plugin.video.stremiobridge.zip`.
4. Nas configurações do **Stremio Bridge**, adicione as URLs `manifest.json` dos seus addons do Stremio (ou entre com sua conta Stremio para sincronizar).
