"""
html_report.py

Modulo utilitario para geracao de um relatorio HTML **unico e autocontido**
(um so arquivo .html, sem pastas ou arquivos auxiliares) usado pelos scripts
de vmware-paths-validation. O arquivo funciona como uma mini-SPA: todas as
"paginas" (secoes) ficam no mesmo documento e a navegacao pelo menu lateral
apenas mostra/esconde a secao correspondente via JavaScript (usando o hash
da URL, ex: `#page-sa-esxi01`), sem recarregar nem depender de outros arquivos.

A estrutura da pagina, o CSS e o JavaScript ficam em
templates/report_template.html (visual no estilo "dashboard": tema
claro/escuro/sistema, barra lateral com icones, cards, tabelas ordenaveis com
filtro e badges). Este modulo gera os trechos dinamicos (menu lateral, faixa
de informacoes, paginas, tabelas, cards) e os insere nos marcadores {{NOME}}
do template.

Menu lateral por host:

    Host (link -> Resumo do Host)
      -> Storage Adapters (secao com a lista de adaptadores do host)
           -> <adapter> (secao de detalhe de um adaptador especifico)
      -> Storage Devices (secao com a lista de devices/LUNs do host)

Uso tipico por um script consumidor (ex: vmware-paths-validation.py):

    builder = SiteBuilder(cluster_name, generated_at=..., vcenter_host=...)
    for host in hosts:
        builder.register_host(host, adapter_device_names)
    builder.set_index_page(heading=..., subtitle=..., content_html=...)
    builder.add_storage_adapters_page(host, heading=..., subtitle=..., content_html=...)
    builder.add_adapter_detail_page(host, adapter, heading=..., subtitle=..., content_html=...)
    builder.add_storage_devices_page(host, heading=..., subtitle=..., content_html=...)
    html = builder.render(page_title=...)
    Path("relatorio.html").write_text(html, encoding="utf-8")

Este modulo cuida apenas da renderizacao (sidebar + shell HTML/CSS/JS comuns,
incluindo tabelas ordenaveis por coluna); a coleta de dados do vCenter fica
nos scripts que o utilizam.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from html import escape
from pathlib import Path

# Classes CSS aplicadas a valores conhecidos de status/estado (ex: coluna
# "Status" dos Storage Adapters e dos Paths, "Operation State" dos Devices).
# Valores nao mapeados caem em "status-neutral". Quando a celula contem mais
# de um valor (lista separada por virgula, ex: operationalState), a pior
# severidade encontrada prevalece (ver `_badge_class_for`).
STATUS_BADGE_CLASS = {
    # saudavel / em uso -> verde
    "online": "status-online",
    "active": "status-online",
    "connected": "status-online",
    "ok": "status-online",
    "novo": "status-online",
    # fora de operacao / erro -> vermelho
    "offline": "status-offline",
    "dead": "status-offline",
    "disconnected": "status-offline",
    "error": "status-offline",
    "erro na coleta": "status-offline",
    "lostcommunication": "status-offline",
    "timeout": "status-offline",
    "divergencia": "status-offline",
    "removido": "status-offline",
    "removida": "status-offline",
    # atencao / degradado -> amarelo
    "standby": "status-warning",
    "disabled": "status-warning",
    "degraded": "status-warning",
    "off": "status-warning",
    "quiesced": "status-warning",
    "alterado": "status-warning",
    "alterada": "status-warning",
    "atencao": "status-warning",
    # indeterminado -> cinza
    "unknown": "status-neutral",
    "unknownstate": "status-neutral",
    "sem alteracao": "status-neutral",
}

_BADGE_SEVERITY_ORDER = ("status-offline", "status-warning", "status-neutral", "status-online")


def _badge_class_for(text: str) -> str:
    """Resolve a classe CSS do badge para um valor (ou lista de valores separados por virgula)."""
    normalized = text.strip().lower()
    if normalized in STATUS_BADGE_CLASS:
        return STATUS_BADGE_CLASS[normalized]

    tokens = [token.strip() for token in normalized.split(",") if token.strip()]
    if not tokens:
        return "status-neutral"

    classes = {STATUS_BADGE_CLASS.get(token, "status-neutral") for token in tokens}
    for severity in _BADGE_SEVERITY_ORDER:
        if severity in classes:
            return severity
    return "status-neutral"


# --------------------------------------------------------------------------
# Icones (Lucide, https://lucide.dev — licenca ISC), embutidos como SVG inline
# --------------------------------------------------------------------------
_ICON_PATHS = {
    "dashboard": '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
    "shield": '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
    "server": '<rect width="20" height="8" x="2" y="2" rx="2" ry="2"/><rect width="20" height="8" x="2" y="14" rx="2" ry="2"/><line x1="6" x2="6.01" y1="6" y2="6"/><line x1="6" x2="6.01" y1="18" y2="18"/>',
    "cpu": '<rect width="16" height="16" x="4" y="4" rx="2"/><rect width="6" height="6" x="9" y="9" rx="1"/><path d="M15 2v2"/><path d="M15 20v2"/><path d="M2 15h2"/><path d="M2 9h2"/><path d="M20 15h2"/><path d="M20 9h2"/><path d="M9 2v2"/><path d="M9 20v2"/>',
    "database": '<ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5V19A9 3 0 0 0 21 19V5"/><path d="M3 12A9 3 0 0 0 21 12"/>',
    "route": '<circle cx="6" cy="19" r="3"/><path d="M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15"/><circle cx="18" cy="5" r="3"/>',
    "layers": '<path d="M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/><path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/><path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>',
    "plug": '<path d="M12 22v-5"/><path d="M9 8V2"/><path d="M15 8V2"/><path d="M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z"/>',
    "check": '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
    "alert": '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    "x": '<circle cx="12" cy="12" r="10"/><path d="m15 9-6 6"/><path d="m9 9 6 6"/>',
    "chevron": '<path d="m6 9 6 6 6-6"/>',
    "calendar": '<path d="M8 2v4"/><path d="M16 2v4"/><rect width="18" height="18" x="3" y="4" rx="2"/><path d="M3 10h18"/>',
    "search": '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
}


def icon(name: str) -> str:
    """Retorna o SVG inline de um icone (ver _ICON_PATHS); string vazia se o nome nao existir."""
    paths = _ICON_PATHS.get(name)
    if not paths:
        return ""
    return (
        '<svg class="i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
        f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{paths}</svg>'
    )


# Id da pagina inicial: o JavaScript do template usa este mesmo valor ("page-index").
INDEX_PAGE_ID = "page-index"


def slugify(value: str) -> str:
    """Converte um nome (ex: host, adaptador) em um identificador seguro para uso em ids HTML."""
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", value.strip())
    return slug.strip("_") or "item"


def host_summary_page_id(host_name: str) -> str:
    return f"page-hs-{slugify(host_name)}"


def storage_adapters_page_id(host_name: str) -> str:
    return f"page-sa-{slugify(host_name)}"


def adapter_detail_page_id(host_name: str, adapter_device: str) -> str:
    return f"page-ad-{slugify(host_name)}-{slugify(adapter_device)}"


def storage_devices_page_id(host_name: str) -> str:
    return f"page-sd-{slugify(host_name)}"


VALIDATION_PAGE_ID = "page-validation"
_DATA_SCRIPT_ID = "vpv-data"


def _nav_link(page_id: str, label: str, *, icon_name: str | None = None, css: str = "", count: int | None = None) -> str:
    icon_html = icon(icon_name) if icon_name else ""
    count_html = f'<span class="nav-count">{count}</span>' if count is not None else ""
    classes = f"tab-btn {css}".strip()
    return (
        f'<a class="{classes}" data-page="{page_id}" href="#{page_id}" title="{escape(label)}">'
        f'{icon_html}<span class="nav-label">{escape(label)}</span>{count_html}</a>'
    )


def _nav_group(link_html: str, children_html: str, label: str) -> str:
    """Grupo recolhivel do menu: link (pagina) + botao de expandir + filhos."""
    return (
        '<div class="nav-group">'
        f'<div class="nav-row">{link_html}'
        f'<button type="button" class="nav-caret" aria-expanded="false" aria-label="Expandir {escape(label)}">'
        f"{icon('chevron')}</button></div>"
        f'<div class="nav-children">{children_html}</div>'
        "</div>"
    )


def _build_sidebar(hosts: list[str], adapters_by_host: dict[str, list[str]], *, has_validation: bool) -> str:
    items = [_nav_link(INDEX_PAGE_ID, "Hosts do cluster", icon_name="dashboard", count=len(hosts))]

    if has_validation:
        items.append(_nav_link(VALIDATION_PAGE_ID, "Validacao de Migracao", icon_name="shield"))

    items.append('<div class="nav-sep"></div>')
    if hosts:
        items.append('<div class="nav-title">Hosts</div>')

    for host_name in hosts:
        adapter_links = "".join(
            _nav_link(adapter_detail_page_id(host_name, adapter_device), adapter_device, css="nav-child")
            for adapter_device in adapters_by_host.get(host_name, [])
        ) or '<div class="nav-empty">Nenhum adaptador</div>'

        adapters_group = _nav_group(
            _nav_link(storage_adapters_page_id(host_name), "Storage Adapters", icon_name="cpu", css="nav-child"),
            adapter_links,
            f"Storage Adapters de {host_name}",
        )
        devices_link = _nav_link(storage_devices_page_id(host_name), "Storage Devices", icon_name="database", css="nav-child")

        # O nome do host e, ao mesmo tempo, um link (leva para o "Resumo do
        # Host") e um grupo recolhivel (botao a direita) com Storage
        # Adapters / Storage Devices.
        items.append(
            _nav_group(
                _nav_link(host_summary_page_id(host_name), host_name, icon_name="server"),
                adapters_group + devices_link,
                host_name,
            )
        )

    return "\n".join(items)


def render_stat_cards(cards: list[dict]) -> str:
    """
    Renderiza um grupo de cards de estatisticas (rotulo + valor + icone).
    Cada item: {"label": str, "value": str|int, "icon": nome em _ICON_PATHS,
    "tone": None|"ok"|"warn"|"bad"|"info"|"neutral"} — "tone" define a cor do icone.
    """
    parts = []
    for card in cards:
        tone = card.get("tone")
        tone_class = f" tone-{tone}" if tone else ""
        parts.append(
            f'<div class="card{tone_class}">'
            f'<span class="card-icon">{icon(card.get("icon") or "dashboard")}</span>'
            f'<div class="label">{escape(str(card["label"]))}</div>'
            f'<div class="value">{escape(str(card["value"]))}</div>'
            "</div>"
        )
    return f'<section class="cards">{"".join(parts)}</section>'


class SiteBuilder:
    """
    Monta um relatorio HTML unico (um so arquivo, sem pastas/paginas separadas)
    com menu lateral de navegacao entre "secoes" (mostradas/escondidas via JS).

    `generated_at` e `vcenter_host` (opcionais) aparecem na faixa de
    informacoes abaixo da barra superior, junto com o nome do cluster.
    """

    def __init__(self, cluster_name: str, *, generated_at: str | None = None, vcenter_host: str | None = None):
        self.cluster_name = cluster_name
        self.generated_at = generated_at
        self.vcenter_host = vcenter_host
        self.hosts: list[str] = []
        self.adapters_by_host: dict[str, list[str]] = {}
        self._sections: list[str] = []
        self._has_validation = False
        self._raw_data: dict | None = None

    def register_host(self, host_name: str, adapter_devices: list[str]) -> None:
        """Registra um host (e seus adaptadores) para aparecer no menu lateral."""
        if host_name not in self.adapters_by_host:
            self.hosts.append(host_name)
        self.adapters_by_host[host_name] = list(adapter_devices)

    def _add_section(self, page_id: str, breadcrumb: str, heading: str, subtitle: str, content_html: str, *, visible: bool) -> None:
        hidden_attr = "" if visible else " hidden"
        subtitle_html = f'<div class="subtitle">{subtitle}</div>' if subtitle else ""
        self._sections.append(
            f'<section class="page" id="{page_id}" data-title="{escape(heading)}"{hidden_attr}>'
            f'<h1 class="page-title">{escape(heading)}</h1>'
            f'<div class="page-head"><div class="breadcrumb">{breadcrumb}</div>{subtitle_html}</div>'
            f"{content_html}"
            "</section>"
        )

    def set_index_page(self, *, heading: str, subtitle: str, content_html: str) -> None:
        self._add_section(
            INDEX_PAGE_ID, f"Cluster / {escape(self.cluster_name)}", heading, subtitle, content_html, visible=True
        )

    def add_host_summary_page(self, host_name: str, *, heading: str, subtitle: str, content_html: str) -> None:
        breadcrumb = f"Cluster / {escape(self.cluster_name)} / {escape(host_name)}"
        self._add_section(
            host_summary_page_id(host_name), breadcrumb, heading, subtitle, content_html, visible=False
        )

    def add_storage_adapters_page(self, host_name: str, *, heading: str, subtitle: str, content_html: str) -> None:
        breadcrumb = f"Cluster / {escape(self.cluster_name)} / {escape(host_name)} / Storage Adapters"
        self._add_section(
            storage_adapters_page_id(host_name), breadcrumb, heading, subtitle, content_html, visible=False
        )

    def add_adapter_detail_page(
        self, host_name: str, adapter_device: str, *, heading: str, subtitle: str, content_html: str
    ) -> None:
        breadcrumb = (
            f"Cluster / {escape(self.cluster_name)} / {escape(host_name)} / Storage Adapters / {escape(adapter_device)}"
        )
        self._add_section(
            adapter_detail_page_id(host_name, adapter_device), breadcrumb, heading, subtitle, content_html, visible=False
        )

    def add_storage_devices_page(self, host_name: str, *, heading: str, subtitle: str, content_html: str) -> None:
        breadcrumb = f"Cluster / {escape(self.cluster_name)} / {escape(host_name)} / Storage Devices"
        self._add_section(
            storage_devices_page_id(host_name), breadcrumb, heading, subtitle, content_html, visible=False
        )

    def add_validation_page(self, *, heading: str, subtitle: str, content_html: str) -> None:
        """Adiciona a pagina de comparacao/validacao (ex: antes/depois de uma migracao de SAN)."""
        self._has_validation = True
        breadcrumb = f"Cluster / {escape(self.cluster_name)} / Validacao de Migracao"
        self._add_section(VALIDATION_PAGE_ID, breadcrumb, heading, subtitle, content_html, visible=False)

    def set_raw_data(self, data: dict) -> None:
        """
        Guarda os dados brutos coletados (por host/device/path) para serem
        embutidos no proprio arquivo HTML gerado. Isso permite que um relatorio
        gerado hoje sirva de "baseline" para uma comparacao futura via
        `--compare-with`, sem precisar de um arquivo de baseline separado.
        """
        self._raw_data = data

    def _toolbar_html(self) -> str:
        items = []
        if self.generated_at:
            items.append(f'<span class="tb-item">{icon("calendar")}Gerado em <b>{escape(self.generated_at)}</b></span>')
        items.append(f'<span class="tb-item">{icon("layers")}Cluster <b>{escape(self.cluster_name)}</b></span>')
        if self.vcenter_host:
            items.append(f'<span class="tb-item">{icon("server")}vCenter <b>{escape(self.vcenter_host)}</b></span>')
        return f'<div class="toolbar">{"".join(items)}</div>'

    def render(self, *, page_title: str) -> str:
        """
        Monta o documento HTML completo preenchendo o template
        (templates/report_template.html) com o menu lateral, a faixa de
        informacoes, todas as secoes e o payload de baseline.
        """
        data_script = ""
        if self._raw_data is not None:
            # Escapa "</" para nao fechar a tag <script> prematuramente caso
            # algum valor contenha esse trecho.
            json_payload = json.dumps(self._raw_data, ensure_ascii=False).replace("</", "<\\/")
            data_script = f'<script type="application/json" id="{_DATA_SCRIPT_ID}">{json_payload}</script>'

        return fill_template(
            load_template(),
            {
                "PAGE_TITLE": escape(page_title),
                "CLUSTER_NAME": escape(self.cluster_name),
                "SIDEBAR": _build_sidebar(self.hosts, self.adapters_by_host, has_validation=self._has_validation),
                "TOOLBAR": self._toolbar_html(),
                "SECTIONS": "\n".join(self._sections),
                "DATA_SCRIPT": data_script,
            },
        )


# --------------------------------------------------------------------------
# Template HTML
# --------------------------------------------------------------------------
TEMPLATE_FILE = Path(__file__).resolve().parent / "templates" / "report_template.html"
_PLACEHOLDER_RE = re.compile(r"\{\{([A-Z_]+)\}\}")


@lru_cache(maxsize=None)
def load_template(path: Path = TEMPLATE_FILE) -> str:
    """Le (uma vez, com cache) o template HTML do relatorio."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise FileNotFoundError(
            f"Template do relatorio nao encontrado: {path}. "
            "A pasta 'templates' precisa estar ao lado de html_report.py."
        ) from None


def fill_template(template: str, values: dict[str, str]) -> str:
    """
    Substitui os marcadores {{NOME}} do template pelos valores informados, em
    uma unica passada: um valor que contenha um texto como '{{SECTIONS}}'
    (ex: vindo do vCenter) nunca e substituido de novo. Marcadores sem valor
    correspondente sao mantidos como estao.
    """
    return _PLACEHOLDER_RE.sub(lambda match: values.get(match.group(1), match.group(0)), template)


def extract_embedded_data(html_text: str) -> dict | None:
    """
    Extrai o payload JSON embutido (por SiteBuilder.set_raw_data) em um
    relatorio HTML previamente gerado. Retorna None se o arquivo nao contiver
    esse payload ou se o JSON estiver invalido.
    """
    match = re.search(
        rf'<script type="application/json" id="{_DATA_SCRIPT_ID}">(.*?)</script>',
        html_text,
        re.DOTALL,
    )
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


class RawHTML(str):
    """
    Marca uma string como HTML ja seguro para insercao direta em uma celula
    de render_table (nao passa por escape(), pois o caller ja escapou/montou
    o HTML manualmente, ex: paths coloridos por diff de baseline).
    """


def _render_badge_group(text: str) -> str:
    """
    Renderiza um badge por valor de `text` (valores separados por virgula
    geram um badge individual cada, sem a virgula entre eles — ex:
    "active, active, dead" -> 3 badges lado a lado, cada um com sua propria cor).
    """
    tokens = [token.strip() for token in text.split(",") if token.strip()] or [text.strip()]
    return "".join(
        f'<span class="status-badge {_badge_class_for(token)}">{escape(token)}</span>' for token in tokens
    )


def badge(text: str) -> str:
    """Badge(s) de status colorido(s) para uso fora de tabelas (ex: ao lado de um titulo)."""
    return _render_badge_group(text)


# Tabelas com mais linhas do que isto ganham automaticamente o campo de filtro.
_AUTO_SEARCH_MIN_ROWS = 5


def render_table(
    columns: list[str],
    rows: list[dict],
    *,
    badge_column: str | None = None,
    badge_columns: list[str] | None = None,
    empty_message: str = "Nenhum registro encontrado.",
    searchable: bool | None = None,
) -> str:
    """
    Renderiza uma tabela HTML ordenavel (via JS injetado por SiteBuilder.render).

    Se `badge_column` e/ou `badge_columns` forem informados, os valores dessas
    colunas sao exibidos como "badges" coloridos (ex: online = verde, offline
    = vermelho), conforme STATUS_BADGE_CLASS. Se a celula contiver varios
    valores separados por virgula, cada um vira um badge individual (ver
    `_render_badge_group`), em vez de um unico badge com a virgula dentro do
    texto. Valores do tipo `RawHTML` sao inseridos diretamente na celula, sem escapar.

    `searchable` controla o campo de filtro acima da tabela; None (padrao)
    exibe o filtro apenas quando a tabela tem mais de _AUTO_SEARCH_MIN_ROWS linhas.
    """
    if not rows:
        return f'<div class="empty-state">{escape(empty_message)}</div>'

    badge_cols = set(badge_columns or [])
    if badge_column:
        badge_cols.add(badge_column)

    header_html = "".join(f"<th>{escape(col)}</th>" for col in columns)

    body_rows = []
    for row in rows:
        cells = []
        for col in columns:
            value = row.get(col, "")
            if isinstance(value, RawHTML):
                cells.append(f"<td>{value}</td>")
                continue
            text = "" if value is None else str(value)
            if col in badge_cols:
                cells.append(f"<td>{_render_badge_group(text)}</td>")
            else:
                cells.append(f"<td>{escape(text)}</td>")
        body_rows.append(f"<tr>{''.join(cells)}</tr>")

    if searchable is None:
        searchable = len(rows) > _AUTO_SEARCH_MIN_ROWS
    head_html = ""
    if searchable:
        head_html = (
            '<div class="panel-head">'
            f'<span class="search-wrap">{icon("search")}'
            '<input class="search" type="search" placeholder="Filtrar..." aria-label="Filtrar tabela"></span>'
            '<span class="row-count"></span>'
            "</div>"
        )

    return (
        '<div class="table-block">'
        f"{head_html}"
        '<div class="table-scroll"><table class="report-table">'
        f"<thead><tr>{header_html}</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>"
        "</table></div></div>"
    )
