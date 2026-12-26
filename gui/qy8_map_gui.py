#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Minimalist desktop GUI for building Clarion QY8xxx OSM map SD images.

Uses Python standard-library ``tkinter``/``ttk`` (zero extra runtime installs)
and reuses ``tools/qy8_sd.py`` and ``tools/qy8_map_pack.py``.

Workflow:
  1. Select a read-only reference QY8 SD card ``.img`` dump.
  2. Filter and check one or more countries/regions from the Geofabrik catalog.
  3. Click ``Download`` to fetch ``.osm.pbf`` extracts into a local cache.
  4. Click ``Patch`` to run local (or WSL2) ``osm2clarion`` and repack the
     selected countries into a compact SD image via ``qy8_map_pack.py``
     (including ``LBA 1`` ``CLARION ID`` shadow-MBR synchronization).

Usage:
  python tools/qy8_map_gui.py
  python tools/qy8_map_gui.py --selftest
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import http.server
import json
import locale
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable
import unicodedata
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.path.join(os.path.dirname(HERE), "tools")
for _sys_dir in (HERE, TOOLS_DIR):
    if os.path.isdir(_sys_dir) and _sys_dir not in sys.path:
        sys.path.insert(0, _sys_dir)

import cardinfo  # noqa: E402
import qy8_map_pack  # noqa: E402
import qy8_sd  # noqa: E402

APP_VERSION = "0.1.0-beta.12"
EULA_VERSION = 1
MIN_FREE_GB = 8.0

_FALLBACK_EULA_TEXT = (
    "OSM2Leaf QY8 Map Builder — License, Map Data & Safety Notice\n\n"
    "Software licensed under GNU GPL-3.0-or-later.\n"
    "Map data (c) OpenStreetMap contributors (ODbL-1.0), extracts by Geofabrik.\n\n"
    "SAFETY & BACKUP DISCLAIMER:\n"
    "- Keep a full, verified .img backup of your factory SD card (e.g. via Leaf SD Tools Companion) stored safely before writing anything.\n"
    "- QY8 SD cards are hardware CID-locked, so write finished images back to the original card (or a CID-cloned card) and revert from your factory backup if needed.\n"
    "- Never operate navigation menus while driving. Always obey road signs.\n"
    "- Provided AS IS without warranty of any kind.\n"
)

UI_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "win_title": "osm2clarion Map Builder (QY7 & QY8)",
        "subtitle": "Clarion QY7 & QY8 · Nissan Leaf & e-NV200 · v{ver}",
        "btn_eula": "EULA / Safety",
        "btn_about": "About",
        "frame_ref": "1. Reference SD Image",
        "lbl_img_path": "Image path:",
        "btn_browse": "Browse...",
        "ref_none": "Select your read-only QY7 or QY8 SD card backup (.img).",
        "ref_inspecting": "Inspecting reference image...",
        "ref_stock": "● {series} full backup: {label} · {tiles} tiles · {size}",
        "ref_compact": "▲ {series} compact image: {label} · {tiles} tiles · {size} (only included countries can be updated)",
        "ref_invalid": "✖ Invalid reference image: {err}",
        "frame_map": "2. OpenStreetMap (OSM) Map Selection",
        "lbl_select_map": "Filter:",
        "filter_placeholder": "Filter maps (e.g. Portugal, Galicia, Azores)...",
        "btn_clear_filter": "✕",
        "btn_clear_sel": "Clear Selection",
        "sel_none": "No regions selected.",
        "sel_summary": "Selected: {names} ({cached} cached, {missing} to download)",
        "cache_hit_badge": "⚡ Fleet Cache HIT — fast repack!",
        "frame_opts": "3. Map Options & Extras",
        "opt_ev": "EV Chargers",
        "opt_poi": "POIs",
        "opt_frway": "Motorway Exits",
        "opt_zcode": "Postcodes (QY8)",
        "opt_cameras": "Speed Cameras",
        "opt_map_icons": "Map Icons",
        "lbl_buildings": "Buildings:",
        "buildings_hint": "off | cities | full (QY8)",
        "lbl_output_mode": "Output:",
        "output_compact": "Compact (selected only)",
        "output_full": "Full card (keep others)",
        "lbl_cws_url": "OpenCARWINGS URL:",
        "cws_placeholder": "Optional (leave blank to keep card setting)",
        "opt_all_drivable": "All drivable roads (tracks, parking & private)",
        "opt_use_cache": "Reuse build cache (fleet mode)",
        "cache_empty": "Cache: empty",
        "cache_info": "Cache: {cnt} build(s), {size}",
        "btn_clear_cache": "Clear Cache",
        "frame_prog": "4. Progress & Activity Log",
        "btn_open_out": "Open Folder",
        "btn_open_log": "Open Log",
        "btn_clear_log": "Clear",
        "status_ready": "Ready",
        "btn_cancel": "Cancel",
        "btn_download": "Download",
        "btn_patch": "Build SD Image",
        "eula_title": "License, Map Data & Safety Notice",
        "eula_check": "I have read and accept the license terms and automotive safety disclaimer.",
        "eula_accept": "Accept & Continue",
        "eula_decline": "Decline & Exit",
        "eula_close": "Close",
        "about_title": "About osm2clarion Map Builder",
        "about_body": (
            "osm2clarion Map Builder v{ver}\n\n"
            "Universal map builder for Clarion QY7 and QY8 navigation head units\n"
            "(Nissan Leaf ZE0 / AZE0 / ZE1 & e-NV200, X08-02 / X08-03).\n\n"
            "Software: GPL-3.0-or-later\n"
            "Map data: © OpenStreetMap contributors (ODbL-1.0)\n"
            "Extracts: Geofabrik GmbH\n"
            "Core engines: osm2clarion & native Rust qy8-extras\n\n"
            "Project: https://github.com/drrcastro/osm2clarion"
        ),
        "dlg_no_map_title": "No map selected",
        "dlg_no_map_body": "Select at least one country or region first.",
        "dlg_no_ref_title": "Missing reference image",
        "dlg_no_ref_body": "Select a reference QY8 SD .img file first.",
        "dlg_ref_err_title": "Cannot inspect reference image",
        "dlg_missing_data_title": "Missing base data in reference image",
        "dlg_compact_title": "Compact reference image detected",
        "dlg_compact_body": (
            "The selected reference image contains only {tiles} map tile(s) "
            "(likely a previously packed image rather than the full 52-tile stock SD backup).\n\n"
            "Updating another country or region works best using your full stock SD backup as reference.\n\n"
            "Continue anyway?"
        ),
        "dlg_sub_title": "Partial-country update selected",
        "dlg_sub_body": (
            "Selected sub-region(s):\n{summary}\n\n"
            "Only the map tile(s) covering the selected sub-region will be rebuilt.\n"
            "Untouched tiles and search records for the rest of the country are preserved.\n"
            "Note: roads of neighbouring areas inside shared boundary tiles may have gaps.\n\n"
            "Continue?"
        ),
        "dlg_space_title": "Low disk space",
        "dlg_space_body": (
            "At least {need:.1f} GiB of free disk space is recommended for map compilation.\n\n"
            "Output folder free: {out_free}\n"
            "Temp folder free:   {tmp_free}\n\n"
            "Continue anyway?"
        ),
        "dlg_dl_title": "Download required",
        "dlg_dl_body": "Download {cnt} missing OSM extract(s) ({names}) before patching?",
        "dlg_save_title": "Save patched QY8 SD image",
        "dlg_bad_out_title": "Invalid output path",
        "dlg_cache_empty_title": "Build cache empty",
        "dlg_cache_empty_body": "There are no cached fleet builds to clear.",
        "dlg_cache_clear_title": "Clear build cache",
        "dlg_cache_clear_body": (
            "Delete {cnt} cached fleet build(s) ({size})?\n"
            "Downloaded OSM .pbf extracts will be kept."
        ),
        "dlg_no_log_title": "No log file",
        "dlg_no_log_body": "No patch log found yet at:\n{path}",
        "dlg_open_log_err": "Cannot open log",
        "dlg_done_title": "Build complete",
        "dlg_done_body": "Successfully built:\n{path}\n\nSize: {size}\nElapsed: {elapsed}\n\nOpen output folder now?",
        "status_dl_done": "Ready — downloaded {cnt} map extract(s)",
        "status_dl_cancel": "Download cancelled",
        "status_dl_err": "Download error: {err}",
        "status_patch_cancel": "Patch cancelled",
        "status_patch_err": "Patch error: {err}",
        "status_cancelling": "Cancelling...",
        "status_cache_cleared": "Cleared fleet build cache ({size} freed)",
        "status_ready_ref": "Ready — {label} ({size})",
    },
    "pt": {
        "win_title": "osm2clarion Map Builder (QY7 & QY8)",
        "subtitle": "Clarion QY7 & QY8 · Nissan Leaf & e-NV200 · v{ver}",
        "btn_eula": "Licença / Segurança",
        "btn_about": "Sobre",
        "frame_ref": "1. Imagem SD de Referência",
        "lbl_img_path": "Caminho:",
        "btn_browse": "Procurar...",
        "ref_none": "Selecione o backup do cartão SD QY7 ou QY8 original (.img, só leitura).",
        "ref_inspecting": "A inspecionar imagem de referência...",
        "ref_stock": "● {series} backup completo: {label} · {tiles} tiles · {size}",
        "ref_compact": "▲ {series} imagem compacta: {label} · {tiles} tiles · {size} (só países incluídos podem ser atualizados)",
        "ref_invalid": "✖ Imagem de referência inválida: {err}",
        "frame_map": "2. Seleção de Mapas OpenStreetMap (OSM)",
        "lbl_select_map": "Filtrar:",
        "filter_placeholder": "Filtrar mapas (ex.: Portugal, Galiza, Açores)...",
        "btn_clear_filter": "✕",
        "btn_clear_sel": "Limpar Seleção",
        "sel_none": "Nenhuma região selecionada.",
        "sel_summary": "Selecionado: {names} ({cached} em cache, {missing} por transferir)",
        "cache_hit_badge": "⚡ Fleet Cache HIT — empacotamento rápido!",
        "frame_opts": "3. Opções e Extras do Mapa",
        "opt_ev": "Postos EV",
        "opt_poi": "POIs",
        "opt_frway": "Saídas Autoestrada",
        "opt_zcode": "Códigos Postais (QY8)",
        "opt_cameras": "Radares de velocidade",
        "opt_map_icons": "Ícones no mapa",
        "lbl_buildings": "Edifícios:",
        "buildings_hint": "off | cities | full (QY8)",
        "lbl_output_mode": "Saída:",
        "output_compact": "Compacto (só selecionados)",
        "output_full": "Cartão completo (manter outros)",
        "lbl_cws_url": "URL OpenCARWINGS:",
        "cws_placeholder": "Opcional (vazio mantém definição do cartão)",
        "opt_all_drivable": "Todas as estradas transitáveis (terra, parques e privadas)",
        "opt_use_cache": "Reutilizar cache de compilação (modo frota)",
        "cache_empty": "Cache: vazia",
        "cache_info": "Cache: {cnt} compilação(ões), {size}",
        "btn_clear_cache": "Limpar Cache",
        "frame_prog": "4. Progresso e Registo de Atividade",
        "btn_open_out": "Abrir Pasta",
        "btn_open_log": "Abrir Log",
        "btn_clear_log": "Limpar",
        "status_ready": "Pronto",
        "btn_cancel": "Cancelar",
        "btn_download": "Transferir",
        "btn_patch": "Gerar Imagem SD",
        "eula_title": "Licença, Dados de Mapa e Aviso de Segurança",
        "eula_check": "Li e aceito os termos da licença e o aviso de segurança automóvel.",
        "eula_accept": "Aceitar e Continuar",
        "eula_decline": "Recusar e Sair",
        "eula_close": "Fechar",
        "about_title": "Sobre osm2clarion Map Builder",
        "about_body": (
            "osm2clarion Map Builder v{ver}\n\n"
            "Construtor universal de mapas para rádios Clarion QY7 e QY8\n"
            "(Nissan Leaf ZE0 / AZE0 / ZE1 & e-NV200, X08-02 / X08-03).\n\n"
            "Software: GPL-3.0-or-later\n"
            "Dados do mapa: © OpenStreetMap contributors (ODbL-1.0)\n"
            "Extratos: Geofabrik GmbH\n"
            "Motores: osm2clarion & Rust qy8-extras\n\n"
            "Projeto: https://github.com/drrcastro/osm2clarion"
        ),
        "dlg_no_map_title": "Nenhum mapa selecionado",
        "dlg_no_map_body": "Selecione primeiro pelo menos um país ou região.",
        "dlg_no_ref_title": "Falta imagem de referência",
        "dlg_no_ref_body": "Selecione primeiro o ficheiro .img de referência do SD QY8.",
        "dlg_ref_err_title": "Não foi possível ler a imagem de referência",
        "dlg_missing_data_title": "Dados base em falta na imagem de referência",
        "dlg_compact_title": "Imagem de referência compacta detetada",
        "dlg_compact_body": (
            "A imagem selecionada contém apenas {tiles} tile(s) de mapa "
            "(provavelmente uma imagem já compactada em vez do backup completo de 52 tiles).\n\n"
            "Para atualizar outro país ou região, recomenda-se usar o backup completo original.\n\n"
            "Continuar mesmo assim?"
        ),
        "dlg_sub_title": "Atualização parcial de país selecionada",
        "dlg_sub_body": (
            "Sub-região(ões) selecionada(s):\n{summary}\n\n"
            "Apenas as tiles que cobrem a sub-região serão recompiladas.\n"
            "As restantes tiles e registos de pesquisa do país são preservados.\n"
            "Nota: estradas de áreas vizinhas dentro da tile de fronteira podem ter lacunas.\n\n"
            "Continuar?"
        ),
        "dlg_space_title": "Pouco espaço em disco",
        "dlg_space_body": (
            "Recomenda-se pelo menos {need:.1f} GiB livres para compilar os mapas.\n\n"
            "Espaço livre no destino: {out_free}\n"
            "Espaço livre em temp:    {tmp_free}\n\n"
            "Continuar mesmo assim?"
        ),
        "dlg_dl_title": "Transferência necessária",
        "dlg_dl_body": "Transferir {cnt} extrato(s) OSM em falta ({names}) antes de gerar a imagem?",
        "dlg_save_title": "Guardar imagem SD QY8 atualizada",
        "dlg_bad_out_title": "Caminho de destino inválido",
        "dlg_cache_empty_title": "Cache vazia",
        "dlg_cache_empty_body": "Não existem compilações em cache para limpar.",
        "dlg_cache_clear_title": "Limpar cache",
        "dlg_cache_clear_body": (
            "Apagar {cnt} compilação(ões) em cache ({size})?\n"
            "Os ficheiros OSM .pbf transferidos serão mantidos."
        ),
        "dlg_no_log_title": "Sem ficheiro de log",
        "dlg_no_log_body": "Ainda não existe nenhum log em:\n{path}",
        "dlg_open_log_err": "Não foi possível abrir o log",
        "dlg_done_title": "Imagem concluída",
        "dlg_done_body": "Criado com sucesso:\n{path}\n\nTamanho: {size}\nTempo: {elapsed}\n\nAbrir a pasta de destino agora?",
        "status_dl_done": "Pronto — {cnt} extrato(s) transferido(s)",
        "status_dl_cancel": "Transferência cancelada",
        "status_dl_err": "Erro na transferência: {err}",
        "status_patch_cancel": "Compilação cancelada",
        "status_patch_err": "Erro na compilação: {err}",
        "status_cancelling": "A cancelar...",
        "status_cache_cleared": "Cache de frota limpa ({size} libertados)",
        "status_ready_ref": "Pronto — {label} ({size})",
    },
}


def detect_default_language() -> str:
    try:
        loc = locale.getlocale()[0] or ""
    except Exception:
        loc = ""
    return "pt" if loc.lower().startswith("pt") else "en"


def tr(lang: str, key: str, **kwargs) -> str:
    table = UI_STRINGS.get(lang) or UI_STRINGS["en"]
    template = table.get(key) or UI_STRINGS["en"].get(key, key)
    return template.format(**kwargs) if kwargs else template


def load_eula_text() -> str:
    p = resource_path("installer", "EULA.txt")
    try:
        if p.is_file():
            return p.read_text(encoding="utf-8")
    except OSError:
        pass
    return _FALLBACK_EULA_TEXT


def _default_settings() -> dict:
    return {
        "language": detect_default_language(),
        "last_ref_img": "",
        "last_out_dir": "",
        "opt_ev": True,
        "opt_poi": True,
        "opt_frway": True,
        "opt_zcode": True,
        "opt_cameras": True,
        "opt_map_icons": True,
        "opt_house": "cities",
        "opt_output_mode": "compact",
        "cws_url": "",
        "opt_all_drivable": True,
        "opt_use_cache": True,
        "eula_accepted_version": 0,
        "window_geometry": "920x740",
    }


def load_settings(cache_dir: Path) -> dict:
    """Load persisted UI settings from ``cache_dir/settings.json`` with safe defaults."""
    defaults = _default_settings()
    path = Path(cache_dir) / "settings.json"
    if not path.is_file():
        return defaults
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return defaults
    except Exception:
        return defaults
    out = dict(defaults)
    for k, dv in defaults.items():
        if k in raw and isinstance(raw[k], type(dv)):
            out[k] = raw[k]
    if out["language"] not in UI_STRINGS:
        out["language"] = "en"
    if out["opt_house"] not in ("off", "cities", "full"):
        out["opt_house"] = "cities"
    if out["opt_output_mode"] not in ("compact", "full"):
        out["opt_output_mode"] = "compact"
    return out


def save_settings(cache_dir: Path, data: dict) -> Path:
    """Atomically write UI settings to ``cache_dir/settings.json``."""
    cdir = Path(cache_dir)
    cdir.mkdir(parents=True, exist_ok=True)
    target = cdir / "settings.json"
    tmp = target.with_name(f".settings.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, target)
    return target


def check_free_space(
    out_dir: Path,
    temp_dir: Path | None = None,
    *,
    min_gb: float = MIN_FREE_GB,
) -> tuple[bool, int, int]:
    """Return ``(ok, out_free_bytes, temp_free_bytes)`` for build pre-flight check."""
    def _nearest_existing(p: Path) -> Path:
        cur = p.resolve()
        while not cur.exists() and cur != cur.parent:
            cur = cur.parent
        return cur

    tdir = temp_dir or Path(tempfile.gettempdir())
    out_free = shutil.disk_usage(_nearest_existing(Path(out_dir))).free
    tmp_free = shutil.disk_usage(_nearest_existing(Path(tdir))).free
    need = int(min_gb * (1024 ** 3))
    return (out_free >= need and tmp_free >= need), out_free, tmp_free


def suggest_output_filename(targets: list[RegionNode], series: str = "QY8") -> str:
    """Build a friendly default output image name from selected targets."""
    prefix = (series or "QY8").strip().lower()
    if prefix not in ("qy7", "qy8"):
        prefix = "qy8"
    if not targets:
        return f"{prefix}_updated.img"
    slugs: list[str] = []
    for n in targets[:3]:
        s = re.sub(r"[^a-z0-9]+", "_", _normalize_text(n.name)).strip("_")
        if s and s not in slugs:
            slugs.append(s)
    if len(targets) > 3:
        slugs.append(f"plus{len(targets) - 3}")
    return f"{prefix}_{'_'.join(slugs) or 'updated'}.img"


def reveal_in_file_manager(path: Path) -> None:
    """Open the file manager highlighting ``path`` (or its parent directory)."""
    p = Path(path)
    if os.name == "nt":
        if p.is_file():
            subprocess.Popen(["explorer", f"/select,{p}"], **_win_no_window_kwargs())
        else:
            os.startfile(str(p.parent if not p.is_dir() else p))  # type: ignore[attr-defined]
    else:
        target = p.parent if p.is_file() else p
        subprocess.Popen(["xdg-open", str(target)], **_win_no_window_kwargs())


def _fmt_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"{hrs:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


GEOFABRIK_INDEX_URL = "https://download.geofabrik.de/index-v1-nogeom.json"
GEOFABRIK_BASE_URL = "https://download.geofabrik.de"
INDEX_MAX_AGE_SECONDS = 7 * 24 * 3600
DOWNLOAD_CHUNK_SIZE = 256 * 1024
USER_AGENT = "OSM2Leaf-QY8MapBuilder/1.0"

TOP_CONTINENT_IDS = frozenset({
    "africa",
    "antarctica",
    "asia",
    "australia-oceania",
    "central-america",
    "europe",
    "north-america",
    "south-america",
})

# Standard Geofabrik Europe slugs for the 42 countries in qy8_map_pack.COUNTRIES.
_EUR_GEOFABRIK_SLUGS: dict[str, str] = {
    "AL": "albania",
    "AD": "andorra",
    "AT": "austria",
    "BA": "bosnia-herzegovina",
    "BE": "belgium",
    "BY": "belarus",
    "BG": "bulgaria",
    "CH": "switzerland",
    "CZ": "czech-republic",
    "DE": "germany",
    "DK": "denmark",
    "EE": "estonia",
    "ES": "spain",
    "FI": "finland",
    "FR": "france",
    "GB": "great-britain",
    "GR": "greece",
    "HR": "croatia",
    "HU": "hungary",
    "IE": "ireland-and-northern-ireland",
    "IT": "italy",
    "LI": "liechtenstein",
    "LT": "lithuania",
    "LU": "luxembourg",
    "LV": "latvia",
    "MC": "monaco",
    "MD": "moldova",
    "ME": "montenegro",
    "MK": "macedonia",
    "NL": "netherlands",
    "NO": "norway",
    "PL": "poland",
    "PT": "portugal",
    "RO": "romania",
    "RS": "serbia",
    "SE": "sweden",
    "SI": "slovenia",
    "SK": "slovakia",
    "SM": "san-marino",
    "TR": "turkey",
    "UA": "ukraine",
    "VA": "vatican-city",
}

_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

# Geofabrik European/island top-level IDs that omit iso3166-1:alpha2.
_GEOFABRIK_ID_ISO2: dict[str, str] = {
    "azores": "PT",
    "madeira": "PT",
    "great-britain": "GB",
    "isle-of-man": "GB",
    "guernsey-jersey": "GB",
    "canary-islands": "ES",
    "faroe-islands": "DK",
    "england": "GB",
    "scotland": "GB",
    "wales": "GB",
    "northern-ireland": "GB",
}

# Overseas sub-regions outside the QY8 European database window.
_UNSUPPORTED_OVERSEAS_IDS = frozenset({
    "bermuda",
    "falklands",
    "guadeloupe",
    "guyane",
    "martinique",
    "mayotte",
    "reunion",
})

# Bundled QY8 area profiles under profiles/ (fallback docs/maps/), matched by bare or europe/ ID.
_BUNDLED_PROFILES: dict[str, str] = {
    "portugal": "portugal-qy8.toml",
    "europe/portugal": "portugal-qy8.toml",
    "azores": "azores-qy8.toml",
    "europe/azores": "azores-qy8.toml",
    "madeira": "madeira-qy8.toml",
    "europe/madeira": "madeira-qy8.toml",
    "canary-islands": "canary-islands-qy8.toml",
    "europe/canary-islands": "canary-islands-qy8.toml",
}

# Explicit bboxes (lat_min, lat_max, lon_min, lon_max) for island/sub-region targets
# outside their parent country's mainland CountrySpec.bbox.
_TARGET_EXTRA_BBOXES: dict[str, tuple[float, float, float, float]] = {
    "azores": (36.8, 39.9, -31.6, -24.8),
    "europe/azores": (36.8, 39.9, -31.6, -24.8),
    "madeira": (32.3, 33.2, -17.5, -16.2),
    "europe/madeira": (32.3, 33.2, -17.5, -16.2),
    "canary-islands": (27.5, 29.5, -18.3, -13.3),
    "europe/canary-islands": (27.5, 29.5, -18.3, -13.3),
}

_ISO2_NUMERIC: dict[str, int] = {
    "AD": 20, "AL": 8, "AT": 40, "BA": 70, "BE": 56, "BG": 100, "BY": 112, "CH": 756,
    "CY": 196, "CZ": 203, "DE": 276, "DK": 208, "EE": 233, "ES": 724, "FI": 246,
    "FO": 234, "FR": 250, "GB": 826, "GR": 300, "HR": 191, "HU": 348, "IE": 372,
    "IS": 352, "IT": 380, "LI": 438, "LT": 440, "LU": 442, "LV": 428, "MC": 492,
    "MD": 498, "ME": 499, "MK": 807, "MT": 470, "NL": 528, "NO": 578, "PL": 616,
    "PT": 620, "RO": 642, "RS": 688, "RU": 643, "SE": 752, "SI": 705, "SK": 703,
    "SM": 674, "TR": 792, "UA": 804, "VA": 336,
}

# Per-country motorway/expressway reference regexes for qy8-extras FRWAY.
_FRWAY_REFS: dict[str, str] = {
    "PT": r"^(A|IC|IP|E)[0-9]+(-[0-9]+)?$",
    "ES": r"^(AP|A|R|AG|C|M|E|GC|TF)-?[0-9]+(-[0-9]+)?$",
    "FR": r"^(A|N|E)[0-9]+([a-z]|-[0-9]+)?$",
    "DE": r"^(A|B|E) ?[0-9]+$",
    "GB": r"^(M|A|E)[0-9]+(\(M\))?$",
    "IE": r"^(M|N|E)[0-9]+$",
    "IT": r"^(A|SS|RA|E)[0-9]+$",
    "NL": r"^(A|N|E)[0-9]+$",
    "BE": r"^(A|R|N|E)[0-9]+$",
    "PL": r"^(A|S|DK|E)[0-9]+$",
    "CH": r"^(A|E)[0-9]+$",
    "AT": r"^(A|S|E)[0-9]+$",
    "SE": r"^(E|Rv|Lv)?[0-9]+$",
    "NO": r"^(E|Rv|Fv)?[0-9]+$",
    "FI": r"^(E|Vt|Kt)?[0-9]+$",
    "CZ": r"^(D|R|I|E)[0-9]+$",
    "GR": r"^(A|EO|E)[0-9]+$",
    "TR": r"^(O|D|E)-?[0-9]+$",
}
_DEFAULT_FRWAY_REFS = r"^(A|M|D|S|AP|IC|IP|E)-?[0-9]+(-[0-9]+)?$"


def bundled_profile_for(node_id: str) -> Path | None:
    """Return path to bundled QY8 profile TOML for ``node_id``, if any."""
    fname = _BUNDLED_PROFILES.get(node_id.strip().lower())
    if not fname:
        return None
    for rel in (("profiles", fname), ("docs", "maps", fname)):
        p = resource_path(*rel)
        if p.is_file():
            return p
    return None


def frway_refs_for(iso2: str) -> str:
    return _FRWAY_REFS.get(iso2.upper(), _DEFAULT_FRWAY_REFS)


def extra_bboxes_for(targets: list[RegionNode]) -> list[tuple[float, float, float, float]]:
    out: list[tuple[float, float, float, float]] = []
    for n in targets:
        bb = _TARGET_EXTRA_BBOXES.get(n.id.strip().lower())
        if bb is not None and bb not in out:
            out.append(bb)
    return out


def is_subregion_node(node: RegionNode) -> bool:
    """Return True when ``node`` is a sub-region under a parent country."""
    return node.parent_id is not None


def o2c_country_query(node: RegionNode) -> str:
    """Return the ``--country`` argument passed to ``osm2clarion build.py init``."""
    slug = node.id.rsplit("/", 1)[-1].strip()
    if node.parent_id is not None or slug.lower() in ("azores", "canary-islands", "madeira"):
        return slug
    return (node.iso2 or slug).upper()


def _pb_read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError("truncated protobuf varint")


def _pb_zigzag_decode(v: int) -> int:
    return (v >> 1) ^ -(v & 1)


def read_pbf_bbox(pbf_path: Path) -> tuple[float, float, float, float] | None:
    """Read ``(lat_min, lat_max, lon_min, lon_max)`` from an OSM PBF ``OSMHeader``."""
    import struct
    import zlib

    try:
        with Path(pbf_path).open("rb") as fh:
            raw_len = fh.read(4)
            if len(raw_len) != 4:
                return None
            hdr_len = struct.unpack(">I", raw_len)[0]
            if hdr_len <= 0 or hdr_len > 65536:
                return None
            blob_hdr = fh.read(hdr_len)
            if len(blob_hdr) != hdr_len:
                return None
            btype = b""
            datasize = 0
            pos = 0
            while pos < len(blob_hdr):
                tag, pos = _pb_read_varint(blob_hdr, pos)
                fn, wt = tag >> 3, tag & 7
                if wt == 2:
                    ln, pos = _pb_read_varint(blob_hdr, pos)
                    val = blob_hdr[pos : pos + ln]
                    pos += ln
                    if fn == 1:
                        btype = val
                elif wt == 0:
                    val, pos = _pb_read_varint(blob_hdr, pos)
                    if fn == 3:
                        datasize = val
                elif wt == 1:
                    pos += 8
                elif wt == 5:
                    pos += 4
                else:
                    return None
            if btype != b"OSMHeader" or datasize <= 0 or datasize > 16 * 1024 * 1024:
                return None
            blob = fh.read(datasize)
            if len(blob) != datasize:
                return None
            raw_data = None
            zlib_data = None
            pos = 0
            while pos < len(blob):
                tag, pos = _pb_read_varint(blob, pos)
                fn, wt = tag >> 3, tag & 7
                if wt == 2:
                    ln, pos = _pb_read_varint(blob, pos)
                    val = blob[pos : pos + ln]
                    pos += ln
                    if fn == 1:
                        raw_data = val
                    elif fn == 3:
                        zlib_data = val
                elif wt == 0:
                    _, pos = _pb_read_varint(blob, pos)
                elif wt == 1:
                    pos += 8
                elif wt == 5:
                    pos += 4
                else:
                    return None
            header = raw_data if raw_data is not None else (zlib.decompress(zlib_data) if zlib_data is not None else None)
            if header is None:
                return None
            pos = 0
            while pos < len(header):
                tag, pos = _pb_read_varint(header, pos)
                fn, wt = tag >> 3, tag & 7
                if wt == 2:
                    ln, pos = _pb_read_varint(header, pos)
                    val = header[pos : pos + ln]
                    pos += ln
                    if fn == 1:
                        coords: dict[int, int] = {}
                        bp = 0
                        while bp < len(val):
                            bt, bp = _pb_read_varint(val, bp)
                            bfn, bwt = bt >> 3, bt & 7
                            if bwt == 0:
                                bv, bp = _pb_read_varint(val, bp)
                                coords[bfn] = _pb_zigzag_decode(bv)
                            elif bwt == 2:
                                bln, bp = _pb_read_varint(val, bp)
                                bp += bln
                            elif bwt == 1:
                                bp += 8
                            elif bwt == 5:
                                bp += 4
                            else:
                                return None
                        if all(k in coords for k in (1, 2, 3, 4)):
                            lon_min = coords[1] / 1e9
                            lon_max = coords[2] / 1e9
                            lat_max = coords[3] / 1e9
                            lat_min = coords[4] / 1e9
                            return (lat_min, lat_max, lon_min, lon_max)
                elif wt == 0:
                    _, pos = _pb_read_varint(header, pos)
                elif wt == 1:
                    pos += 8
                elif wt == 5:
                    pos += 4
                else:
                    return None
    except Exception:
        return None
    return None


class CancelledError(RuntimeError):
    """Raised when the user cancels an active download or patch operation."""


def resource_path(*parts: str) -> Path:
    """Resolve bundled data paths both from source checkout and PyInstaller."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath(*parts)


def _normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.casefold().strip()


def _extract_iso2(raw: object) -> str | None:
    if isinstance(raw, str) and len(raw) == 2 and raw.isalpha():
        return raw.upper()
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and len(item) == 2 and item.isalpha():
                return item.upper()
    return None


def _extract_iso2_from_subdivision(raw: object) -> str | None:
    """Extract ISO2 country prefix from ``iso3166-2`` entries like ``RS-KM``."""
    candidates: list[str] = []
    if isinstance(raw, str):
        candidates.append(raw)
    elif isinstance(raw, list):
        candidates.extend(item for item in raw if isinstance(item, str))
    for item in candidates:
        if "-" in item:
            pfx = item.split("-", 1)[0].strip()
            if len(pfx) == 2 and pfx.isalpha():
                return pfx.upper()
    return None


def _clean_region_name(name: str) -> str:
    stripped = _HTML_TAG_RE.sub(" ", name)
    return " ".join(stripped.split())


def _fmt_bytes(n: int) -> str:
    val = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if val < 1024.0 or unit == "GiB":
            return f"{val:.2f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{val:.2f} GiB"


# ---------------------------------------------------------------------------
# Region catalog & Geofabrik index parsing
# ---------------------------------------------------------------------------

@dataclass
class RegionNode:
    id: str
    name: str
    parent_id: str | None
    pbf_url: str | None
    iso2: str | None
    children: list[str] = field(default_factory=list)


class RegionCatalog:
    """Hierarchical catalog of countries and sub-regions."""

    def __init__(self, nodes: dict[str, RegionNode], roots: list[str]):
        self.nodes = nodes
        self.roots = roots

    def descendants(self, node_id: str) -> list[str]:
        out: list[str] = []
        stack = list(self.nodes[node_id].children)
        while stack:
            cid = stack.pop()
            out.append(cid)
            stack.extend(self.nodes[cid].children)
        return out

    def leaves(self, node_id: str) -> list[str]:
        node = self.nodes[node_id]
        if not node.children:
            return [node_id]
        out: list[str] = []
        for cid in node.children:
            out.extend(self.leaves(cid))
        return out

    def ancestors(self, node_id: str) -> list[str]:
        out: list[str] = []
        cur = self.nodes[node_id].parent_id
        while cur and cur in self.nodes:
            out.append(cur)
            cur = self.nodes[cur].parent_id
        return out


def parse_geofabrik_index(data: dict, *, supported_only: bool = True) -> RegionCatalog:
    """Parse Geofabrik ``index-v1-nogeom.json`` into a country-rooted catalog."""
    raw_features = data.get("features")
    if not isinstance(raw_features, list):
        raise ValueError("invalid Geofabrik index: missing 'features' list")

    nodes: dict[str, RegionNode] = {}
    for feat in raw_features:
        props = feat.get("properties") if isinstance(feat, dict) else None
        if not isinstance(props, dict):
            continue
        nid = props.get("id")
        name = props.get("name")
        if not isinstance(nid, str) or not isinstance(name, str) or not nid:
            continue
        parent = props.get("parent")
        if not isinstance(parent, str) or not parent:
            parent = None
        urls = props.get("urls") if isinstance(props.get("urls"), dict) else {}
        pbf_url = urls.get("pbf") if isinstance(urls.get("pbf"), str) else None
        iso2 = (
            _extract_iso2(props.get("iso3166-1:alpha2"))
            or _extract_iso2_from_subdivision(props.get("iso3166-2"))
            or _GEOFABRIK_ID_ISO2.get(nid)
        )
        nodes[nid] = RegionNode(
            id=nid,
            name=_clean_region_name(name),
            parent_id=parent,
            pbf_url=pbf_url,
            iso2=iso2,
        )

    # Lift direct children of top-level continents to roots so countries appear
    # alphabetically at top level (while omitting pure continent nodes).
    for cid in TOP_CONTINENT_IDS:
        nodes.pop(cid, None)

    for node in nodes.values():
        if node.parent_id in TOP_CONTINENT_IDS or (
            node.parent_id is not None and node.parent_id not in nodes
        ):
            node.parent_id = None

    roots: list[str] = []
    for node in nodes.values():
        if node.parent_id is None:
            roots.append(node.id)
        else:
            nodes[node.parent_id].children.append(node.id)

    # Sort roots and every children list alphabetically by display name.
    key_fn = lambda nid: _normalize_text(nodes[nid].name)
    roots.sort(key=key_fn)
    for node in nodes.values():
        node.children.sort(key=key_fn)

    # Propagate ISO2 downward to sub-regions that omit iso3166-1:alpha2.
    stack = list(roots)
    while stack:
        nid = stack.pop()
        parent_iso = nodes[nid].iso2
        for cid in nodes[nid].children:
            if not nodes[cid].iso2 and parent_iso:
                nodes[cid].iso2 = parent_iso
            stack.append(cid)

    if supported_only:
        nodes = {
            nid: n
            for nid, n in nodes.items()
            if nid.rsplit("/", 1)[-1].lower() not in _UNSUPPORTED_OVERSEAS_IDS
            and n.iso2 is not None
            and n.iso2 in qy8_map_pack.COUNTRIES
        }
        for n in nodes.values():
            if n.parent_id is not None and n.parent_id not in nodes:
                n.parent_id = None
            n.children = [cid for cid in n.children if cid in nodes]
        roots = sorted(
            (nid for nid, n in nodes.items() if n.parent_id is None),
            key=lambda nid: _normalize_text(nodes[nid].name),
        )

    return RegionCatalog(nodes, roots)


def build_fallback_catalog() -> RegionCatalog:
    """Offline fallback catalog containing only supported QY8 EUR countries."""
    nodes: dict[str, RegionNode] = {}

    def add(nid: str, name: str, parent_id: str | None, pbf_rel: str | None, iso2: str | None) -> None:
        url = f"{GEOFABRIK_BASE_URL}/{pbf_rel}" if pbf_rel else None
        nodes[nid] = RegionNode(id=nid, name=name, parent_id=parent_id, pbf_url=url, iso2=iso2)

    for spec in qy8_map_pack.COUNTRIES.values():
        slug = _EUR_GEOFABRIK_SLUGS.get(spec.code)
        pbf_rel = f"europe/{slug}-latest.osm.pbf" if slug else None
        add(f"europe/{slug}" if slug else f"europe/{spec.code.lower()}", spec.name, None, pbf_rel, spec.code)

    # Supported Atlantic island extracts shipped with bundled QY8 profiles.
    add("azores", "Azores", None, "europe/azores/azores-latest.osm.pbf", "PT")
    add("canary-islands", "Canary Islands", None, "europe/canary-islands/canary-islands-latest.osm.pbf", "ES")

    roots: list[str] = []
    for node in nodes.values():
        if node.parent_id is None:
            roots.append(node.id)
        else:
            nodes[node.parent_id].children.append(node.id)

    key_fn = lambda nid: _normalize_text(nodes[nid].name)
    roots.sort(key=key_fn)
    for node in nodes.values():
        node.children.sort(key=key_fn)
    return RegionCatalog(nodes, roots)


def default_cache_dir() -> Path:
    env_dir = os.environ.get("OSM2LEAF_CACHE_DIR")
    if env_dir:
        return Path(env_dir)
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            return Path(local_app) / "OSM2Leaf"
    return Path.home() / ".cache" / "osm2leaf"


def load_or_fetch_catalog(cache_dir: Path, allow_network: bool = True) -> RegionCatalog:
    """Load cached Geofabrik index (<=7 days old), fetch it, or fall back."""
    cache_file = cache_dir / "geofabrik-index.json"
    try:
        if cache_file.exists():
            age = time.time() - cache_file.stat().st_mtime
            if age < INDEX_MAX_AGE_SECONDS or not allow_network:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                return parse_geofabrik_index(data)
    except Exception:
        pass

    if allow_network:
        part_file = cache_file.with_suffix(".json.part")
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(GEOFABRIK_INDEX_URL, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read()
            parsed = json.loads(raw.decode("utf-8"))
            catalog = parse_geofabrik_index(parsed)
            part_file.write_bytes(raw)
            os.replace(part_file, cache_file)
            return catalog
        except Exception:
            if part_file.exists():
                try:
                    part_file.unlink()
                except OSError:
                    pass
            # Fall back to stale cache before built-in minimal catalog.
            if cache_file.exists():
                try:
                    data = json.loads(cache_file.read_text(encoding="utf-8"))
                    return parse_geofabrik_index(data)
                except Exception:
                    pass

    return build_fallback_catalog()


# ---------------------------------------------------------------------------
# Pure-Python tri-state selection & accent-insensitive filtering
# ---------------------------------------------------------------------------

class SelectionState:
    """Tracks checked leaves in a RegionCatalog with tri-state roll-up."""

    def __init__(self, catalog: RegionCatalog):
        self.catalog = catalog
        self._checked_leaves: set[str] = set()

    def node_state(self, node_id: str) -> str:
        leaves = self.catalog.leaves(node_id)
        if not leaves:
            return "unchecked"
        hit = sum(1 for lid in leaves if lid in self._checked_leaves)
        if hit == 0:
            return "unchecked"
        if hit == len(leaves):
            return "checked"
        return "partial"

    def toggle(self, node_id: str) -> None:
        leaves = self.catalog.leaves(node_id)
        if self.node_state(node_id) == "checked":
            self._checked_leaves.difference_update(leaves)
        else:
            self._checked_leaves.update(leaves)

    def minimal_pbf_targets(self) -> list[RegionNode]:
        """Return minimal covering PBF nodes without downloading redundant children."""
        out: list[RegionNode] = []

        def walk(nid: str) -> None:
            node = self.catalog.nodes[nid]
            state = self.node_state(nid)
            if state == "unchecked":
                return
            if state == "checked" and node.pbf_url:
                out.append(node)
                return
            if node.children:
                for cid in node.children:
                    walk(cid)
            elif node.pbf_url:
                out.append(node)

        for rid in self.catalog.roots:
            walk(rid)
        return out

    def selected_country_codes(self) -> list[str]:
        codes = {n.iso2 for n in self.minimal_pbf_targets() if n.iso2}
        return sorted(codes)

    def filter_visible(self, query: str) -> set[str]:
        q = _normalize_text(query)
        if not q:
            return set(self.catalog.nodes.keys())
        visible: set[str] = set()
        for nid, node in self.catalog.nodes.items():
            haystack = _normalize_text(node.name)
            iso_match = node.iso2 is not None and node.iso2.casefold() == q
            if q in haystack or iso_match:
                visible.add(nid)
                visible.update(self.catalog.ancestors(nid))
                visible.update(self.catalog.descendants(nid))
        return visible


# ---------------------------------------------------------------------------
# Reference image inspection
# ---------------------------------------------------------------------------

def inspect_reference_image(path: Path) -> dict:
    """Validate a QY7 or QY8 SD card image read-only and return summary metadata."""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"reference image not found: {p}")

    # Prefer upstream tools/cardinfo.py for universal QY7 + QY8 detection.
    ci = None
    try:
        ci = cardinfo.read(str(p))
    except Exception:
        ci = None

    if ci is not None:
        if ci.japanese:
            raise ValueError(
                f"Japanese {ci.series or 'Clarion'} cards ({ci.db_code or 'JPN'}) use a different map format and are not supported."
            )
        series = ci.series or "QY8"
        db_info = (ci.db_code or "").split("|", 1)[0].strip()
        lba1_synced = False
        part_count = 0
        p0_lba = 0
        p1_lba = None
        try:
            with p.open("rb") as raw_fh:
                lba0 = raw_fh.read(qy8_sd.SECTOR)
                lba1 = raw_fh.read(qy8_sd.SECTOR)
                if series == "QY8":
                    lba1_synced = lba1[:10] == b"CLARION ID" and lba1[446:512] == lba0[446:512]
        except OSError:
            pass
        clarion_id = "CLARION ID" if lba1_synced else (f"{series} SD")
        try:
            with qy8_sd.Fat32Image(p) as sd:
                part_count = len(sd.partitions)
                p0_lba = sd.partitions[0]["lba_start"]
                p1_lba = sd.partitions[1]["lba_start"] if part_count > 1 else None
                if series == "QY8":
                    cid = sd.read_clarion_id()
                    if cid:
                        clarion_id = cid
        except Exception:
            pass
        return {
            "size_bytes": ci.size,
            "series": series,
            "generation": ci.generation,
            "app": ci.app or "",
            "market": ci.market or "",
            "japanese": bool(ci.japanese),
            "data_version": ci.data_version or "",
            "stock_size": bool(ci.stock_size),
            "clarion_id": clarion_id,
            "db_info": db_info,
            "partition_count": part_count,
            "p0_lba": p0_lba,
            "p1_lba": p1_lba,
            "lba1_synced": lba1_synced,
            "tile_count": int(ci.tiles),
        }

    # Fallback for minimal synthetic fixtures without DB_INFO.TXT/HDD_INFO.TXT.
    with qy8_sd.Fat32Image(p) as sd:
        clarion_id = sd.read_clarion_id()
        db_raw = sd.read_file("VER_INFO/DB_INFO.TXT")
        db_info = ""
        series = "QY8"
        if db_raw:
            first_line = db_raw.decode("ascii", errors="replace").splitlines()[0]
            db_info = first_line.split("|", 1)[0].strip()
        else:
            hdd_raw = sd.read_file("VER_INFO/HDD_INFO.TXT")
            if hdd_raw:
                series = "QY7"
                first_line = hdd_raw.decode("ascii", errors="replace").splitlines()[0]
                db_info = first_line.split("|", 1)[0].strip()

        sd.fh.seek(0)
        lba0 = sd.fh.read(qy8_sd.SECTOR)
        lba1 = sd.fh.read(qy8_sd.SECTOR)
        lba1_synced = series == "QY8" and lba1[:10] == b"CLARION ID" and lba1[446:512] == lba0[446:512]

        p0_lba = sd.partitions[0]["lba_start"]
        p1_lba = sd.partitions[1]["lba_start"] if len(sd.partitions) > 1 else None
        tile_count = 0
        try:
            mp = sd.find_entry("MAPAL001")
            if mp is not None and mp["is_dir"]:
                tile_count = sum(
                    1
                    for e in sd.list_dir(mp["cluster"])
                    if not e["is_dir"] and e["name"].upper().startswith("B") and e["name"].upper().endswith(".DAT")
                )
        except Exception:
            tile_count = 0
        return {
            "size_bytes": sd.size,
            "series": series,
            "generation": None,
            "app": "",
            "market": "",
            "japanese": False,
            "data_version": "",
            "stock_size": False,
            "clarion_id": clarion_id,
            "db_info": db_info,
            "partition_count": len(sd.partitions),
            "p0_lba": p0_lba,
            "p1_lba": p1_lba,
            "lba1_synced": lba1_synced,
            "tile_count": tile_count,
        }


_SYNTH_TILE_SLUGS = frozenset({"azores"})


def check_reference_coverage(
    ref_img: Path,
    targets: list[RegionNode],
    pbf_paths: list[Path] | None = None,
) -> dict:
    """Verify read-only that ``ref_img`` holds base search/map files for ``targets``."""
    import mesh_grid

    present_tiles: set[str] = set()
    present_ordinals: set[int] = set()
    series = "QY8"
    ic_bytes: bytes | None = None
    with qy8_sd.Fat32Image(Path(ref_img)) as sd:
        if sd.read_file("VER_INFO/HDD_INFO.TXT") and not sd.read_file("VER_INFO/DB_INFO.TXT"):
            series = "QY7"
        try:
            mp = sd.find_entry("MAPAL001")
            if mp is not None and mp["is_dir"]:
                for e in sd.list_dir(mp["cluster"]):
                    up = e["name"].upper()
                    if not e["is_dir"] and up.startswith("B") and up.endswith(".DAT"):
                        present_tiles.add(up[:-4])
        except Exception:
            pass
        try:
            r1 = sd.find_entry("REFER001")
            if r1 is not None and r1["is_dir"]:
                for e in sd.list_dir(r1["cluster"]):
                    m = re.match(r"^ADDRE(\d{3})\.DAT", e["name"].upper())
                    if not e["is_dir"] and m:
                        present_ordinals.add(int(m.group(1)))
            if series == "QY7":
                ic_bytes = sd.read_file("REFER001/ICODE001.DAT")
        except Exception:
            pass

    tile_boxes: list[tuple[float, float, float, float]] = []
    for stem in present_tiles:
        try:
            tile_boxes.append(mesh_grid.tile_box(stem + ".DAT"))
        except ValueError:
            continue

    missing_search: list[str] = []
    missing_tiles: list[str] = []
    unsupported: list[str] = []
    for idx, node in enumerate(targets):
        iso2 = (node.iso2 or "").upper()
        spec = qy8_map_pack.COUNTRIES.get(iso2)
        if spec is None:
            unsupported.append(f"{node.name} ({iso2 or '?'})")
            continue
        if series == "QY7" and ic_bytes is not None:
            try:
                import icode_io as _icode_io
                ord_1b = int(_icode_io.iso_ordinal(ic_bytes, _ISO2_NUMERIC[iso2])) + 1
                if present_ordinals and ord_1b not in present_ordinals:
                    missing_search.append(f"{node.name} ({iso2}, REFER001/ADDRE{ord_1b:03d})")
            except Exception:
                pass
        elif series == "QY8" and spec.ordinal not in present_ordinals:
            missing_search.append(f"{node.name} ({iso2}, REFER001/ADDRE{spec.ordinal:03d})")
        slug = node.id.rsplit("/", 1)[-1].lower()
        if slug not in _SYNTH_TILE_SLUGS:
            bb = _TARGET_EXTRA_BBOXES.get(node.id.strip().lower())
            if bb is None and pbf_paths is not None and idx < len(pbf_paths) and is_subregion_node(node):
                bb = read_pbf_bbox(pbf_paths[idx])
            if bb is None:
                bb = spec.bbox
            if tile_boxes and not any(qy8_map_pack.tile_intersects_bbox(tb, bb) for tb in tile_boxes):
                missing_tiles.append(node.name)

    return {
        "present_tiles": len(present_tiles),
        "present_ordinals": sorted(present_ordinals),
        "missing_search": missing_search,
        "missing_tiles": missing_tiles,
        "unsupported": unsupported,
    }


def format_coverage_error(cov: dict) -> str:
    """Format a clear user-facing error explaining missing base data on a compact SD image."""
    parts: list[str] = []
    if cov.get("unsupported"):
        parts.append("Unsupported country/region: " + ", ".join(cov["unsupported"]) + ".")
    if cov.get("missing_search"):
        parts.append(
            "Missing base search index (REFER001) on this image for: "
            + ", ".join(cov["missing_search"])
            + "."
        )
    if cov.get("missing_tiles"):
        parts.append(
            "Missing base map tile(s) (MAPAL001) on this image for: "
            + ", ".join(cov["missing_tiles"])
            + "."
        )
    parts.append(
        f"This reference image only has {cov.get('present_tiles', 0)} map tile(s) "
        f"and {len(cov.get('present_ordinals', []))} country index(es) "
        "(it was likely stripped by a previous compact build).\n"
        "Select your full original 52-tile stock SD card backup as the Reference Image."
    )
    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Geofabrik PBF downloader
# ---------------------------------------------------------------------------

def pbf_cache_path(cache_dir: Path, node: RegionNode) -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", node.id.replace("/", "_"))
    return cache_dir / "pbf" / f"{safe_id}-latest.osm.pbf"


def download_pbfs(
    targets: list[RegionNode],
    cache_dir: Path,
    on_progress: Callable[[str], None],
    cancel_event: threading.Event,
    on_percent: Callable[[float], None] | None = None,
) -> list[Path]:
    """Download missing Geofabrik PBF extracts atomically into ``cache_dir``."""
    if not targets:
        raise ValueError("no regions selected")
    pbf_dir = cache_dir / "pbf"
    pbf_dir.mkdir(parents=True, exist_ok=True)
    results: list[Path] = []

    for idx, node in enumerate(targets, start=1):
        if cancel_event.is_set():
            raise CancelledError("download cancelled")
        if not node.pbf_url:
            raise ValueError(f"region has no PBF URL: {node.name}")

        base_pct = (idx - 1) * 100.0 / len(targets)
        span_pct = 100.0 / len(targets)
        dest = pbf_cache_path(cache_dir, node)
        if dest.is_file() and dest.stat().st_size > 0:
            on_progress(f"[{idx}/{len(targets)}] Cached: {node.name} ({_fmt_bytes(dest.stat().st_size)})")
            if on_percent is not None:
                on_percent(base_pct + span_pct)
            results.append(dest)
            continue

        part = dest.with_name(dest.name + ".part")
        on_progress(f"[{idx}/{len(targets)}] Downloading {node.name}...")
        req = urllib.request.Request(node.pbf_url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp, part.open("wb") as out:
                total_hdr = resp.headers.get("Content-Length")
                total = int(total_hdr) if total_hdr and total_hdr.isdigit() else 0
                got = 0
                last_report = 0.0
                while True:
                    if cancel_event.is_set():
                        raise CancelledError("download cancelled")
                    chunk = resp.read(DOWNLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    out.write(chunk)
                    got += len(chunk)
                    now = time.monotonic()
                    if now - last_report >= 0.25:
                        last_report = now
                        if total > 0:
                            pct = min(100.0, got * 100.0 / total)
                            on_progress(
                                f"[{idx}/{len(targets)}] Downloading {node.name}: "
                                f"{pct:.1f}% ({_fmt_bytes(got)} / {_fmt_bytes(total)})"
                            )
                            if on_percent is not None:
                                on_percent(base_pct + span_pct * (pct / 100.0))
                        else:
                            on_progress(
                                f"[{idx}/{len(targets)}] Downloading {node.name}: {_fmt_bytes(got)}"
                            )
            os.replace(part, dest)
            on_progress(f"[{idx}/{len(targets)}] Downloaded {node.name} ({_fmt_bytes(dest.stat().st_size)})")
            if on_percent is not None:
                on_percent(base_pct + span_pct)
            results.append(dest)
        except Exception:
            if part.exists():
                try:
                    part.unlink()
                except OSError:
                    pass
            raise

    return results


# ---------------------------------------------------------------------------
# Local / WSL2 osm2clarion + qy8_map_pack pipeline
# ---------------------------------------------------------------------------

def win_to_wsl_path(path: Path) -> str:
    """Convert a Windows drive path to ``/mnt/<drive>/...``; leave POSIX as-is."""
    s = str(path)
    m = _WIN_DRIVE_RE.match(s)
    if not m:
        return s.replace("\\", "/")
    drive = m.group(1).lower()
    rest = m.group(2).replace("\\", "/")
    return f"/mnt/{drive}/{rest}"


def validate_output_path(ref_img: Path, out_img: Path) -> None:
    """Ensure the output image never overwrites the reference image."""
    if out_img.resolve() == ref_img.resolve():
        raise ValueError("output image path must differ from the reference image")


def _win_no_window_kwargs() -> dict:
    """Return ``creationflags=CREATE_NO_WINDOW`` on Windows to suppress console popups."""
    if os.name == "nt":
        flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if flag:
            return {"creationflags": flag}
    return {}


class SubprocessFailedError(RuntimeError):
    """Raised when a streamed subprocess exits non-zero, retaining tail output."""

    def __init__(self, message: str, lines: list[str]):
        super().__init__(message)
        self.lines = lines


_DEFAULT_ALLOW_FAILURES = (
    'check_allow_failures = ["junction_marks", "coarse_shapes", '
    '"road_continuity", "area_untouched", "drives", "addr_scope_check", '
    '"edge_entries", "l2_edge_triples", "addr_joined"]'
)


def extract_allow_neighbour_arg(lines: list[str]) -> str | None:
    """Extract the CSV argument suggested by ``osm2clarion`` ``--allow-neighbour``."""
    for line in reversed(lines):
        m = re.search(r"--allow-neighbour\s+([A-Za-z0-9_,-]+)", line)
        if m:
            return m.group(1)
    return None


def _inject_allow_failures(profile_path: Path) -> None:
    """Ensure a generated ``*.profile.toml`` includes ``check_allow_failures``."""
    if not profile_path.is_file():
        return
    text = profile_path.read_text(encoding="utf-8")
    if "check_allow_failures" in text:
        return
    if "[build]" not in text:
        return
    updated = text.replace("[build]", f"[build]\n{_DEFAULT_ALLOW_FAILURES}", 1)
    profile_path.write_text(updated, encoding="utf-8", newline="\n")


def _find_generated_profile(local_dir: Path, iso2: str) -> Path:
    """Locate the ``*.profile.toml`` written by ``build.py init`` (named by country slug)."""
    if local_dir.is_dir():
        matches = sorted(local_dir.glob("*.profile.toml"))
        if matches:
            return matches[0]
    return local_dir / f"{iso2.lower()}.profile.toml"


_O2C_PHASE_FRAC: dict[str, float] = {
    "factory": 0.05,
    "osm": 0.12,
    "strip": 0.22,
    "roads": 0.35,
    "coarse": 0.50,
    "sec4": 0.58,
    "background": 0.65,
    "cameras": 0.74,
    "icons": 0.78,
    "icode": 0.81,
    "addr": 0.84,
    "inter": 0.90,
    "master": 0.94,
    "card": 0.96,
}

_EXTRAS_PHASE_FRAC: dict[str, float] = {
    "LOADED stock_point": 0.08,
    "EV BUILD OK": 0.22,
    "ZCODE BUILD OK": 0.34,
    "FRWAY BUILD OK": 0.48,
    "POI BUILD OK": 0.70,
    "HOUSE BUILD OK": 0.96,
    "ALL DONE": 1.00,
}


def estimate_pipeline_progress(
    line: str,
    step_idx: int,
    total_steps: int,
    has_extras: bool,
) -> float | None:
    """Map pipeline log lines to an overall ``0.0..100.0`` completion percentage."""
    if line.startswith("Done — wrote "):
        return 100.0
    if line.startswith("Cache hit "):
        return 25.0
    if line.startswith("Saving fleet build cache"):
        return 96.0
    if line.startswith("Packing compact QY8 SD image"):
        return 90.0
    # Allocate [0..75%] across osm2clarion steps, [75..90%] extras, [90..100%] pack+cache.
    o2c_end = 75.0 if has_extras else 88.0
    steps = max(1, total_steps)
    step_base = (max(1, step_idx) - 1) * (o2c_end / steps)
    step_span = o2c_end / steps

    if line.startswith("===== "):
        phase = line[6:].strip().split()[0].lower()
        frac = _O2C_PHASE_FRAC.get(phase)
        if frac is not None:
            return min(99.0, step_base + step_span * frac)
    if line.startswith("checked; card renamed to"):
        return min(99.0, step_base + step_span)
    if line.startswith("Extracting stock REFER001/REFER002"):
        return o2c_end + 1.0
    if line.startswith("Building selected extras with Rust"):
        return o2c_end + 2.0
    for marker, frac in _EXTRAS_PHASE_FRAC.items():
        if line.startswith(marker):
            ex_span = 90.0 - o2c_end
            ex_base = o2c_end + (max(1, step_idx) - 1) * (ex_span / steps)
            return min(90.0, ex_base + (ex_span / steps) * frac)
    return None


def _probe_python_osmium(py_exe: str) -> bool:
    try:
        r = subprocess.run(
            [py_exe, "-c", "import osmium"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
            **_win_no_window_kwargs(),
        )
        return r.returncode == 0
    except Exception:
        return False


def _candidate_native_backends(
    app_dir: Path,
    extra_dirs: list[Path] | None = None,
    *,
    is_frozen: bool = False,
) -> list[tuple[Path, list[Path]]]:
    """Return ordered ``(osm2clarion_dir, python_candidates)`` pairs to probe."""
    pairs: list[tuple[Path, list[Path]]] = []
    seen: set[str] = set()

    def add(o2c_dir: Path) -> None:
        key = str(o2c_dir)
        if key in seen:
            return
        seen.add(key)
        pys = [
            app_dir / "python" / "python.exe",
            app_dir / "python" / "python",
            o2c_dir / ".venv" / "bin" / "python",
            o2c_dir / ".venv" / "Scripts" / "python.exe",
        ]
        if not is_frozen:
            pys.append(Path(sys.executable))
        pairs.append((o2c_dir, pys))

    # Prefer bundled sibling osm2clarion + embeddable python (installed .exe).
    add(app_dir / "osm2clarion")
    if extra_dirs:
        for d in extra_dirs:
            add(d)
    # Support running directly from an osm2clarion checkout.
    if not is_frozen and (app_dir / "build.py").is_file():
        add(app_dir)
    add(app_dir.parent / "osm2clarion")
    add(Path.home() / "osm2clarion")
    return pairs


@dataclass
class ExtrasOptions:
    """User-selectable navigation extra layers and road/output/cache options."""

    ev: bool = True
    poi: bool = True
    frway: bool = True
    zcode: bool = True
    cameras: bool = True
    map_icons: bool = True
    house_mode: str = "cities"  # "off" | "cities" | "full"
    output_mode: str = "compact"  # "compact" | "full"
    cws_url: str = ""
    all_drivable: bool = True
    use_build_cache: bool = True

    def validate(self) -> None:
        if self.house_mode not in ("off", "cities", "full"):
            raise ValueError(f"invalid house_mode: {self.house_mode!r}")
        if self.output_mode not in ("compact", "full"):
            raise ValueError(f"invalid output_mode: {self.output_mode!r}")

    def any_enabled(self) -> bool:
        return bool(self.ev or self.poi or self.frway or self.zcode or self.house_mode != "off")

    def estimated_minutes(self, rust_native: bool = True) -> int:
        if rust_native:
            mins = 0
            if self.ev:
                mins += 1
            if self.zcode:
                mins += 1
            if self.frway:
                mins += 1
            if self.poi:
                mins += 1
            if self.house_mode == "cities":
                mins += 2
            elif self.house_mode == "full":
                mins += 2
            return mins
        mins = 0
        if self.ev:
            mins += 3
        if self.zcode:
            mins += 12
        if self.frway:
            mins += 15
        if self.poi:
            mins += 15
        if self.house_mode == "cities":
            mins += 25
        elif self.house_mode == "full":
            mins += 180
        return mins


def detect_extras_backend(app_dir: Path | None = None, *, is_frozen: bool | None = None) -> dict:
    """Locate the native Rust ``qy8-extras`` binary first, else Python ``qy8_extras.py``."""
    if is_frozen is None:
        is_frozen = bool(getattr(sys, "frozen", False))
    if app_dir is None:
        app_dir = (
            Path(sys.executable).resolve().parent
            if is_frozen
            else Path(__file__).resolve().parent.parent
        )
    candidates = [
        app_dir / "qy8-extras.exe",
        app_dir / "qy8-extras",
        app_dir / "rust" / "qy8-extras" / "target" / "release" / "qy8-extras.exe",
        app_dir / "rust" / "qy8-extras" / "target" / "release" / "qy8-extras",
    ]
    for cand in candidates:
        if cand.is_file():
            return {"mode": "rust", "exe": str(cand)}
    if os.name == "nt" and shutil.which("wsl"):
        try:
            r = subprocess.run(
                ["wsl", "--", "bash", "-lc", 'test -x "$HOME/work/rust_target/release/qy8-extras" && echo "$HOME/work/rust_target/release/qy8-extras"'],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
                **_win_no_window_kwargs(),
            )
            wsl_exe = r.stdout.strip().splitlines()[0].strip() if r.stdout.strip() else ""
            if r.returncode == 0 and wsl_exe:
                return {"mode": "rust-wsl", "exe": wsl_exe}
        except Exception:
            pass
    return {"mode": "python", "exe": str(resource_path("tools", "qy8_extras.py"))}


def detect_osm2clarion_backend() -> dict:
    """Locate a working native or WSL2 ``osm2clarion`` checkout."""
    is_frozen = bool(getattr(sys, "frozen", False))
    app_dir = (
        Path(sys.executable).resolve().parent
        if is_frozen
        else Path(__file__).resolve().parent.parent
    )
    extra: list[Path] = []
    env_dir = os.environ.get("OSM2CLARION_DIR")
    if env_dir:
        extra.append(Path(env_dir))

    for cand, py_candidates in _candidate_native_backends(
        app_dir, extra_dirs=extra, is_frozen=is_frozen
    ):
        if not (cand / "build.py").is_file():
            continue
        for py in py_candidates:
            if py.is_file() and _probe_python_osmium(str(py)):
                return {"mode": "native", "dir": str(cand), "python": str(py)}

    if os.name == "nt" and shutil.which("wsl"):
        probe_script = (
            'for d in "$HOME/osm2clarion" /home/*/osm2clarion; do '
            'if [ -f "$d/build.py" ] && [ -x "$d/.venv/bin/python" ]; then '
            'echo "$d"; break; fi; done'
        )
        try:
            r = subprocess.run(
                ["wsl", "--", "bash", "-lc", probe_script],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                **_win_no_window_kwargs(),
            )
            wsl_dir = r.stdout.strip().splitlines()[0].strip() if r.stdout.strip() else ""
            if r.returncode == 0 and wsl_dir:
                return {
                    "mode": "wsl",
                    "dir": wsl_dir,
                    "python": f"{wsl_dir}/.venv/bin/python",
                }
        except Exception:
            pass

    raise RuntimeError(
        "Could not find a working osm2clarion installation (native or WSL2). "
        "Clone https://github.com/albertbm/osm2clarion to ~/osm2clarion (or set "
        "OSM2CLARION_DIR) with its .venv configured."
    )


def _discover_o2c_extras_inputs(work_dir: Path) -> tuple[list[Path], list[Path], Path | None]:
    """Locate rebuilt tile DATs, ``*.shapes.json``, and boundary WKB under ``work_dir``."""
    tiles: list[Path] = []
    shapes: list[Path] = []
    if work_dir.is_dir():
        for sp in sorted(work_dir.glob("*.shapes.json")):
            stem = sp.name[: -len(".shapes.json")]
            cand_tile = work_dir / "MAPAL001" / f"{stem}.DAT"
            if not cand_tile.is_file():
                cand_tile = work_dir / f"{stem}.roads.DAT"
            if cand_tile.is_file():
                tiles.append(cand_tile)
                shapes.append(sp)
    boundary: Path | None = None
    for rel in (("area_boundary.wkb",), ("icons", "boundary.wkb"), ("bg-inside.wkb",)):
        cand = work_dir.joinpath(*rel)
        if cand.is_file():
            boundary = cand
            break
    return tiles, shapes, boundary


def _pick_error_summary(
    lines: list[str], rc: int, fail_names: list[str] | None = None
) -> str:
    # A check step can print thousands of detail lines after its [FAIL] lines,
    # so those names are collected separately while streaming (see below).
    if fail_names:
        return f"check failed: {', '.join(fail_names)} (see last_patch.log)"
    if not lines:
        return f"exit code {rc}"
    for line in reversed(lines):
        if "CalledProcessError" in line:
            # e.g. ...card_check.py', '--tiles', ... returned non-zero exit status 1
            m = re.search(r"([A-Za-z0-9_]+\.py)", line)
            if m:
                return f"{m.group(1)} failed (see last_patch.log)"
            return line
    markers = ("ModuleNotFoundError", "ImportError", "SystemExit", "Error:", "error:")
    for line in reversed(lines):
        if any(m in line for m in markers):
            return line
    if len(lines) >= 2:
        return f"{lines[-2]} | {lines[-1]}"
    return lines[-1]


def _stream_subprocess(
    cmd: list[str],
    on_progress: Callable[[str], None],
    cancel_event: threading.Event,
    proc_holder: list,
    cwd: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> list[str]:
    if cancel_event.is_set():
        raise CancelledError("patch cancelled")
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "OSM2LEAF_HIDE_CONSOLE": "1",
    }
    if extra_env:
        env.update(extra_env)
    log_fh = None
    try:
        log_dir = default_cache_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        log_fh = (log_dir / "last_patch.log").open("a", encoding="utf-8", errors="replace")
        log_fh.write(f"\n=== CMD: {' '.join(cmd)} ===\n")
        log_fh.flush()
    except OSError:
        log_fh = None
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        **_win_no_window_kwargs(),
    )
    proc_holder.clear()
    proc_holder.append(proc)
    last_lines: list[str] = []
    fail_names: list[str] = []

    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            if cancel_event.is_set():
                proc.terminate()
                raise CancelledError("patch cancelled")
            line = raw_line.strip()
            if line:
                if log_fh is not None:
                    try:
                        log_fh.write(line + "\n")
                        log_fh.flush()
                    except OSError:
                        pass
                last_lines.append(line)
                if len(last_lines) > 40:
                    last_lines.pop(0)
                on_progress(line)
                m = re.match(r"\[FAIL\]\s+([A-Za-z0-9_]+)", line)
                if m and m.group(1) not in fail_names:
                    fail_names.append(m.group(1))
        rc = proc.wait()
        if cancel_event.is_set():
            raise CancelledError("patch cancelled")
        if rc != 0:
            tail = _pick_error_summary(last_lines, rc, fail_names)
            raise SubprocessFailedError(f"osm2clarion failed (rc={rc}): {tail}", last_lines)
        return last_lines
    finally:
        if log_fh is not None:
            try:
                log_fh.close()
            except OSError:
                pass
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
        proc_holder.clear()


def extract_stock_extras_from_image(ref_img: Path, country_num: int, dst_dir: Path) -> dict:
    """Extract stock QY8 REFER001/REFER002 files and a tile header template from ``ref_img``."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    mapping = {
        f"REFER002/POINT{country_num:03d}.DAT": "ev_stock.DAT",
        "REFER002/COORD001.DAT": "coord_stock.DAT",
        f"REFER001/ZCODE{country_num:03d}.DAT.cmp": "zcode_stock.cmp",
        f"REFER001/ZCODE{country_num:03d}.DAT.ind": "zcode_stock.ind",
        f"REFER001/FRWAY{country_num:03d}.DAT.cmp": "frway_stock.cmp",
        f"REFER001/FRWAY{country_num:03d}.DAT.ind": "frway_stock.ind",
        f"REFER001/POINT{country_num:03d}.DAT.cmp": "point_stock.cmp",
        f"REFER001/POINT{country_num:03d}.DAT.ind": "point_stock.ind",
    }
    extracted: dict[str, str] = {}
    with qy8_sd.Fat32Image(ref_img) as sd:
        for src_rel, dst_name in mapping.items():
            raw = sd.read_file(src_rel)
            if raw is not None:
                out_p = dst_dir / dst_name
                out_p.write_bytes(raw)
                extracted[dst_name] = str(out_p)
        # Decompress point_stock.{cmp,ind} -> point_stock.DAT for SpatialLadder if present.
        if "point_stock.cmp" in extracted and "point_stock.ind" in extracted:
            import struct as _struct
            import zlib as _zlib

            cmp_b = (dst_dir / "point_stock.cmp").read_bytes()
            ind_b = (dst_dir / "point_stock.ind").read_bytes()
            if len(ind_b) >= 16:
                n_blk = _struct.unpack_from("<I", ind_b, 8)[0]
                offs = list(_struct.unpack_from(f"<{n_blk}I", ind_b, 16)) + [len(cmp_b)]
                parts = [_zlib.decompress(cmp_b[offs[i] : offs[i + 1]]) for i in range(n_blk)]
                pt_dat = dst_dir / "point_stock.DAT"
                pt_dat.write_bytes(b"".join(parts))
                extracted["point_stock.DAT"] = str(pt_dat)
        # Grab first MAPAL001/B*.DAT header (0x1000 bytes) as HOUSE001 version/bounds template.
        try:
            map_ent = sd.find_entry("MAPAL001")
            if map_ent is not None and map_ent["is_dir"]:
                for ent in sd.list_dir(map_ent["cluster"]):
                    up = ent["name"].upper()
                    if not ent["is_dir"] and up.startswith("B") and up.endswith(".DAT"):
                        raw_tile = sd.read_file(f"MAPAL001/{ent['name']}", max_bytes=0x1000)
                        if raw_tile and len(raw_tile) >= 0x1000:
                            tpl = dst_dir / "template.DAT"
                            tpl.write_bytes(raw_tile[:0x1000])
                            extracted["template.DAT"] = str(tpl)
                            break
        except Exception:
            pass
    return extracted


# ---------------------------------------------------------------------------
# Fleet / multi-SD compiled map build cache
# ---------------------------------------------------------------------------

BUILD_CACHE_SCHEMA = 5
_CACHE_BACKEND_FILES = (
    "build.py",
    "tools/osm_roads.py",
    "tools/fa_encode.py",
    "tools/rd_encode.py",
    "tools/lev_roads.py",
)


def build_cache_root(cache_dir: Path | None = None) -> Path:
    return (cache_dir or default_cache_dir()) / "build_cache"


def _backend_fingerprint(backend: dict | None) -> str:
    """Hash patched osm2clarion sources on disk so upgrades auto-invalidate old caches."""
    h = hashlib.sha256()
    h.update(f"schema:{BUILD_CACHE_SCHEMA}".encode("ascii"))
    if backend and backend.get("mode") == "native" and backend.get("dir"):
        o2c_root = Path(backend["dir"])
        for rel in _CACHE_BACKEND_FILES:
            p = o2c_root / rel
            if p.is_file():
                h.update(rel.encode("ascii"))
                h.update(p.read_bytes())
    elif backend:
        h.update(f"{backend.get('mode')}:{backend.get('dir')}".encode("utf-8"))
    return h.hexdigest()[:16]


def compute_build_cache_key(
    ref_info: dict,
    targets: list[RegionNode],
    pbf_paths: list[Path],
    extras: ExtrasOptions,
    *,
    backend: dict | None = None,
) -> str | None:
    """Compute a deterministic cache key for compiled OSM map + extras overlays.

    Returns ``None`` if the reference image lacks a ``DB_INFO`` version stamp
    (preventing unsafe cross-version reuse).
    """
    db_info = (ref_info.get("db_info") or "").strip()
    if not db_info:
        return None
    supported_codes = sorted({n.iso2.upper() for n in targets if n.iso2 and n.iso2.upper() in qy8_map_pack.COUNTRIES})
    if not supported_codes:
        return None

    target_entries = []
    for node, pbf in zip(targets, pbf_paths):
        st = Path(pbf).stat()
        target_entries.append({
            "id": node.id,
            "iso2": (node.iso2 or "").upper(),
            "pbf_name": Path(pbf).name,
            "pbf_size": st.st_size,
            "pbf_mtime_ns": st.st_mtime_ns,
        })

    payload = {
        "schema": BUILD_CACHE_SCHEMA,
        "series": ref_info.get("series", "QY8"),
        "base_db_info": db_info,
        "countries": supported_codes,
        "targets": target_entries,
        "extras": {
            "ev": bool(extras.ev),
            "poi": bool(extras.poi),
            "frway": bool(extras.frway),
            "zcode": bool(extras.zcode),
            "cameras": bool(extras.cameras),
            "map_icons": bool(extras.map_icons),
            "house_mode": extras.house_mode,
            "output_mode": extras.output_mode,
            "cws_url": (extras.cws_url or "").strip(),
        },
        "all_drivable": bool(extras.all_drivable),
        "backend_sig": _backend_fingerprint(backend),
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    code_tag = "-".join(supported_codes[:4])
    if len(supported_codes) > 4:
        code_tag += f"-plus{len(supported_codes) - 4}"
    safe_db = re.sub(r"[^A-Za-z0-9._-]+", "_", db_info)
    return f"{code_tag}_{safe_db}_{digest}"


def load_build_cache(cache_dir: Path, key: str) -> Path | None:
    """Return the cached ``overlay/`` directory for ``key`` if complete, else ``None``."""
    entry = build_cache_root(cache_dir) / key
    overlay = entry / "overlay"
    if (entry / ".complete").is_file() and overlay.is_dir():
        return overlay
    return None


def _stream_fat_to_file(sd: qy8_sd.Fat32Image, ent: dict, dest: Path) -> int:
    dest.parent.mkdir(parents=True, exist_ok=True)
    total = 0
    with dest.open("wb") as out:
        for chunk in qy8_map_pack._iter_src_file(sd, ent["cluster"], ent["size"]):
            out.write(chunk)
            total += len(chunk)
    return total


def save_build_cache(
    cache_dir: Path,
    key: str,
    built_img: Path,
    countries: list[qy8_map_pack.CountrySpec],
    extras_overlay: Path | None,
    manifest: dict,
    *,
    extra_bboxes: list[tuple[float, float, float, float]] | None = None,
) -> Path:
    """Atomically save compiled ``MAPAL001/REFER001/REFER002/HOUSE001`` overlay for fleet reuse."""
    root = build_cache_root(cache_dir)
    root.mkdir(parents=True, exist_ok=True)
    entry = root / key
    tmp = root / f".{key}.{os.getpid()}.tmp"
    if tmp.exists():
        shutil.rmtree(tmp, ignore_errors=True)
    overlay = tmp / "overlay"
    overlay.mkdir(parents=True, exist_ok=True)

    ordinals = {c.ordinal for c in countries}
    file_count = 0
    total_bytes = 0
    try:
        with qy8_sd.Fat32Image(built_img) as sd:
            root_map = {e["name"].upper(): e for e in sd.list_dir(sd.bpb["root_clus"])}

            # 1. Compiled MAPAL001 tiles + LEV3456R.DAT for selected countries.
            mapal_ent = root_map.get("MAPAL001")
            if mapal_ent and mapal_ent["is_dir"]:
                all_m = sd.list_dir(mapal_ent["cluster"])
                kept_m = {
                    n.upper()
                    for n in qy8_map_pack.select_map_tiles(
                        [e["name"] for e in all_m if not e["is_dir"]], countries, extra_bboxes
                    )
                }
                for e in all_m:
                    if not e["is_dir"] and e["name"].upper() in kept_m:
                        total_bytes += _stream_fat_to_file(sd, e, overlay / "MAPAL001" / e["name"])
                        file_count += 1

            # 2. Compiled REFER001 country files + global index tables (ICODE001/COORD/ZIPFR).
            r1_ent = root_map.get("REFER001")
            if r1_ent and r1_ent["is_dir"]:
                for e in sd.list_dir(r1_ent["cluster"]):
                    if not e["is_dir"] and qy8_map_pack.should_keep_refer_file(e["name"], ordinals):
                        total_bytes += _stream_fat_to_file(sd, e, overlay / "REFER001" / e["name"])
                        file_count += 1

            # 3. Compiled REFER002 (EV charging stations + COORD001).
            r2_ent = root_map.get("REFER002")
            if r2_ent and r2_ent["is_dir"]:
                for e in sd.list_dir(r2_ent["cluster"]):
                    if not e["is_dir"]:
                        total_bytes += _stream_fat_to_file(sd, e, overlay / "REFER002" / e["name"])
                        file_count += 1

        # 4. Merge Rust/Python extras overlay on top (REFER001/REFER002/HOUSE001/MAPAL001).
        if extras_overlay is not None and extras_overlay.is_dir():
            for sub in ("MAPAL001", "REFER001", "REFER002", "HOUSE001"):
                src_sub = extras_overlay / sub
                if not src_sub.is_dir():
                    continue
                dst_sub = overlay / sub
                dst_sub.mkdir(parents=True, exist_ok=True)
                for fp in src_sub.iterdir():
                    if fp.is_file():
                        dst_fp = dst_sub / fp.name
                        prev_sz = dst_fp.stat().st_size if dst_fp.is_file() else None
                        shutil.copy2(fp, dst_fp)
                        new_sz = dst_fp.stat().st_size
                        if prev_sz is None:
                            file_count += 1
                            total_bytes += new_sz
                        else:
                            total_bytes += new_sz - prev_sz

        meta = {
            **manifest,
            "cache_key": key,
            "created_at": int(time.time()),
            "file_count": file_count,
            "total_bytes": total_bytes,
        }
        (tmp / "manifest.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        (tmp / ".complete").write_text("ok\n", encoding="utf-8")

        if entry.exists():
            shutil.rmtree(entry, ignore_errors=True)
        os.replace(tmp, entry)
        return entry / "overlay"
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True)
        raise


def build_cache_stats(cache_dir: Path | None = None) -> tuple[int, int]:
    """Return ``(entry_count, total_bytes)`` stored in the fleet build cache."""
    root = build_cache_root(cache_dir)
    if not root.is_dir():
        return 0, 0
    entries = 0
    total = 0
    for child in root.iterdir():
        if not child.is_dir():
            continue
        if (child / ".complete").is_file():
            entries += 1
        for dirpath, _dirnames, filenames in os.walk(child):
            for fn in filenames:
                try:
                    total += (Path(dirpath) / fn).stat().st_size
                except OSError:
                    pass
    return entries, total


def clear_build_cache(cache_dir: Path | None = None) -> int:
    """Delete all cached fleet builds and return the number of bytes freed."""
    _, before = build_cache_stats(cache_dir)
    root = build_cache_root(cache_dir)
    if root.is_dir():
        shutil.rmtree(root, ignore_errors=True)
    return before


def effective_output_mode(ref_info: dict, extras: ExtrasOptions) -> str:
    """Return ``'full'`` unconditionally for QY7 cards (preserves 100 MB ROM prefix)."""
    if (ref_info.get("series") or "QY8").upper() == "QY7":
        return "full"
    return extras.output_mode if extras.output_mode in ("compact", "full") else "compact"


def _toml_quote(value: str) -> str:
    return json.dumps(str(value))


def write_local_override_toml(path: Path, series: str, extras: ExtrasOptions) -> Path:
    """Write a ``--local`` TOML override so ``build.py`` applies GUI options cleanly."""
    lines = [
        "[build]",
        f"cameras = {'true' if extras.cameras else 'false'}",
        f"map_icons = {'true' if extras.map_icons else 'false'}",
    ]
    if (series or "QY8").upper() == "QY7":
        lines.extend([
            f"point = {'true' if extras.poi else 'false'}",
            f"ev = {'true' if extras.ev else 'false'}",
            f"frway = {'true' if extras.frway else 'false'}",
        ])
    cws = (extras.cws_url or "").strip()
    if cws:
        lines.insert(0, f"cws_url = {_toml_quote(cws)}")
        lines.insert(1, "")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def generate_recipe_toml(base_img: str, store_dir: str, entries: list[dict]) -> str:
    """Build a ``build.py --recipe`` TOML for multi-country border-joined builds."""
    lines = [
        f"base = {_toml_quote(base_img)}",
        f"store = {_toml_quote(store_dir)}",
        "",
    ]
    for e in entries:
        lines.append("[[country]]")
        lines.append(f"profile = {_toml_quote(e['profile'])}")
        lines.append(f"osm = {_toml_quote(e['osm'])}")
        if e.get("local"):
            lines.append(f"local = {_toml_quote(e['local'])}")
        if e.get("area"):
            lines.append(f"area = {_toml_quote(e['area'])}")
        lines.append("")
    return "\n".join(lines)


def _can_use_recipe(targets: list[RegionNode]) -> bool:
    """Return True when multi-country targets can use ``build.py --recipe`` cleanly."""
    if len(targets) < 2:
        return False
    seen_iso: set[str] = set()
    for n in targets:
        if is_subregion_node(n):
            return False
        slug = n.id.rsplit("/", 1)[-1].lower()
        if slug in _SYNTH_TILE_SLUGS or n.id.strip().lower() in _TARGET_EXTRA_BBOXES:
            return False
        iso2 = (n.iso2 or "").upper()
        if not iso2 or iso2 in seen_iso:
            return False
        seen_iso.add(iso2)
    return True


def apply_overlay_to_full_qy8_card(
    card_img: Path,
    overlay_dir: Path,
    backend: dict,
    emit: Callable[[str], None],
    cancel_event: threading.Event,
    proc_holder: list,
) -> None:
    """Write ``qy8-extras`` overlay files onto a full QY8 image via upstream tools."""
    import struct as _struct

    writes: list[str] = []
    drstr_args: list[str] = []
    house_count = 0
    for folder in ("REFER001", "REFER002", "HOUSE001"):
        sub = overlay_dir / folder
        if not sub.is_dir():
            continue
        for entry in sorted(sub.iterdir()):
            if not entry.is_file():
                continue
            writes.append(f"{folder}:{entry.name}={entry}")
            up = entry.name.upper()
            if up.endswith(".DAT.CMP"):
                ind = sub / (entry.name[:-4] + ".ind")
                if not ind.is_file():
                    ind = sub / (entry.name[:-4] + ".IND")
                if ind.is_file():
                    ind_b = ind.read_bytes()
                    if len(ind_b) >= 4:
                        plain_sz = _struct.unpack_from("<I", ind_b, 0)[0]
                        drstr_args.append(f"{folder}:{entry.name[:-4]}={plain_sz}")
            elif up.endswith(".DAT.IND"):
                continue
            else:
                drstr_args.append(f"{folder}:{entry.name}={entry.stat().st_size}")
                if folder == "HOUSE001" and up.endswith(".DAT"):
                    house_count += 1
    if not writes:
        return

    o2c_dir = backend["dir"]
    o2c_py = backend["python"]
    is_wsl = backend["mode"] == "wsl"

    def _run_tool(script: str, args: list[str]) -> None:
        if is_wsl:
            cmd = ["wsl", "--", o2c_py, f"{o2c_dir}/tools/{script}", *args]
            _stream_subprocess(cmd, emit, cancel_event, proc_holder)
        else:
            cmd = [o2c_py, str(Path(o2c_dir) / "tools" / script), *args]
            _stream_subprocess(cmd, emit, cancel_event, proc_holder, cwd=o2c_dir)

    card_arg = win_to_wsl_path(card_img.resolve()) if is_wsl else str(card_img.resolve())
    norm_writes = []
    for item in writes:
        spec, src = item.split("=", 1)
        norm_src = win_to_wsl_path(Path(src).resolve()) if is_wsl else src
        norm_writes.append(f"{spec}={norm_src}")
    emit(f"Applying {len(writes)} QY8 extras file(s) onto full SD card...")
    _run_tool("fatedit.py", [card_arg, "--write", *norm_writes])
    _run_tool("drstr_refresh.py", [card_arg, *drstr_args])
    if house_count > 0:
        emit(f"Note: {house_count} HOUSE001 building file(s) written onto full QY8 card.")


def run_patch_pipeline(
    ref_img: Path,
    out_img: Path,
    targets: list[RegionNode],
    pbf_paths: list[Path],
    on_progress: Callable[[str], None],
    cancel_event: threading.Event,
    proc_holder: list,
    extras: ExtrasOptions | None = None,
    on_percent: Callable[[float], None] | None = None,
    cache_dir: Path | None = None,
) -> dict:
    """Compile selected OSM PBFs via osm2clarion for QY7 or QY8 SD images."""
    ref_img = Path(ref_img)
    out_img = Path(out_img)
    validate_output_path(ref_img, out_img)
    ref_info = inspect_reference_image(ref_img)
    if extras is None:
        extras = ExtrasOptions()
    extras.validate()

    series = (ref_info.get("series") or "QY8").upper()
    eff_mode = effective_output_mode(ref_info, extras)

    if len(targets) != len(pbf_paths) or not targets:
        raise ValueError("matching non-empty targets and PBF paths are required")

    iso_codes = sorted({n.iso2 for n in targets if n.iso2})
    supported_codes = [c for c in iso_codes if c in qy8_map_pack.COUNTRIES]
    if not supported_codes:
        raise ValueError(
            "selected regions are not mapped to supported European country ordinals "
            f"({', '.join(iso_codes) or 'unknown'})"
        )
    cov = check_reference_coverage(ref_img, targets, pbf_paths=pbf_paths)
    if cov["missing_search"] or cov["missing_tiles"] or cov["unsupported"]:
        raise ValueError(format_coverage_error(cov))

    eff_cache_dir = cache_dir or default_cache_dir()
    countries = qy8_map_pack.parse_country_codes(",".join(supported_codes))
    speech_dirs = qy8_map_pack.parse_speech_dirs(None, countries)
    extra_bboxes = extra_bboxes_for(targets)
    has_extras = extras.any_enabled() and series == "QY8"
    cur_step = [1]
    last_pct = [0.0]

    def _emit(line: str) -> None:
        on_progress(line)
        if on_percent is not None:
            est = estimate_pipeline_progress(line, cur_step[0], len(targets), has_extras)
            if est is not None and est >= last_pct[0]:
                last_pct[0] = est
                on_percent(est)

    # Probe backend first so the cache key reflects the exact installed patches.
    backend: dict | None = None
    backend_err: Exception | None = None
    try:
        backend = detect_osm2clarion_backend()
    except Exception as exc:
        backend_err = exc

    cache_key: str | None = None
    if series == "QY8" and eff_mode == "compact" and extras.use_build_cache and not os.environ.get("OSM2LEAF_OVERLAY_DIR"):
        cache_key = compute_build_cache_key(ref_info, targets, pbf_paths, extras, backend=backend)
        if cache_key is not None:
            cached_overlay = load_build_cache(eff_cache_dir, cache_key)
            if cached_overlay is not None:
                _emit(f"Cache hit ({cache_key}) — reusing compiled maps & extras (skipping compilation)!")
                _emit(f"Packing compact QY8 SD image ({', '.join(supported_codes)})...")
                pack_res = qy8_map_pack.pack_image(
                    ref_img,
                    out_img,
                    countries,
                    speech_dirs,
                    overlay_dir=cached_overlay,
                    extra_bboxes=extra_bboxes,
                )
                pack_res["cache_hit"] = True
                pack_res["cache_key"] = cache_key
                _emit(
                    f"Done — wrote {out_img.name} ({_fmt_bytes(pack_res['output_bytes'])}) [from fleet cache]"
                )
                return pack_res

    if backend is None:
        assert backend_err is not None
        raise backend_err

    extras_backend = detect_extras_backend()
    mode = backend["mode"]
    o2c_dir = backend["dir"]
    o2c_py = backend["python"]
    road_env = {"OSM2LEAF_ALL_DRIVABLE": "1" if extras.all_drivable else "0"}
    on_progress(
        f"Using {mode} osm2clarion at {o2c_dir} (series={series}, output={eff_mode}, "
        f"extras={extras_backend['mode'] if series == 'QY8' else 'upstream'}, "
        f"all_drivable={'on' if extras.all_drivable else 'off'})"
    )
    if series == "QY7":
        on_progress(
            "QY7 card detected: keeping full-card output mode so the ~100 MB Windows CE ROM prefix stays intact. "
            "Remember to re-lock the finished SD card with your unit's CMD42 password (LeafSDTools)."
        )
    sub_targets = [n for n in targets if is_subregion_node(n)]
    if sub_targets:
        on_progress(
            "Partial-country update: rebuilding tile(s) covering "
            + ", ".join(n.name for n in sub_targets)
            + " while preserving untouched tiles and search records for the rest of the country."
        )
    if len(targets) > 1:
        # Warn if multiple selected targets share overlapping 8x8 MAPAL001 tile cells.
        import math as _math

        cell_owners: dict[tuple[int, int], list[str]] = {}
        for n, pbf_p in zip(targets, pbf_paths):
            bb = _TARGET_EXTRA_BBOXES.get(n.id.strip().lower()) or (
                read_pbf_bbox(pbf_p) if is_subregion_node(n) else None
            )
            if bb is None and n.iso2 and n.iso2.upper() in qy8_map_pack.COUNTRIES:
                bb = qy8_map_pack.COUNTRIES[n.iso2.upper()].bbox
            if bb is None:
                continue
            lat0, lat1, lon0, lon1 = bb
            y0, y1 = _math.floor(lat0 * 1.5 / 8), _math.floor((lat1 - 1e-6) * 1.5 / 8)
            x0, x1 = _math.floor((lon0 + 924) / 8), _math.floor((lon1 - 1e-6 + 924) / 8)
            for cy in range(y0, y1 + 1):
                for cx in range(x0, x1 + 1):
                    cell_owners.setdefault((cy, cx), []).append(n.name)
        overlaps = sorted({tuple(sorted(set(owners))) for owners in cell_owners.values() if len(set(owners)) > 1})
        if overlaps:
            pairs_txt = "; ".join(" & ".join(p) for p in overlaps[:5])
            on_progress(
                f"Warning: overlapping MAPAL001 tile cell(s) between {pairs_txt} — "
                "the later build step overwrites roads inside shared boundary tiles."
            )

    stage_id = f"osm2leaf_gui_{os.getpid()}_{int(time.time())}"
    wsl_stage = f"/tmp/{stage_id}"
    native_stage: Path | None = None

    def _run_o2c(args: list[str]) -> list[str]:
        if mode == "wsl":
            cmd = [
                "wsl", "--", "env", f"OSM2LEAF_ALL_DRIVABLE={road_env['OSM2LEAF_ALL_DRIVABLE']}",
                o2c_py, f"{o2c_dir}/build.py", *args,
            ]
            return _stream_subprocess(cmd, _emit, cancel_event, proc_holder, extra_env=road_env)
        cmd = [o2c_py, str(Path(o2c_dir) / "build.py"), *args]
        return _stream_subprocess(cmd, _emit, cancel_event, proc_holder, cwd=o2c_dir, extra_env=road_env)

    def _run_o2c_init(init_args: list[str]) -> None:
        try:
            _run_o2c(init_args)
        except SubprocessFailedError as exc:
            nbr = extract_allow_neighbour_arg(exc.lines)
            if not nbr:
                raise
            _emit(f"Allowing overlapping neighbours ({nbr}) and retrying init...")
            _run_o2c([*init_args, "--allow-neighbour", nbr])

    step_work_dirs: list[tuple[RegionNode, Path, str]] = []
    try:
        if mode == "wsl":
            ref_wsl = win_to_wsl_path(ref_img.resolve())
            _stream_subprocess(
                ["wsl", "--", "bash", "-lc", f"mkdir -p '{wsl_stage}' && cp '{ref_wsl}' '{wsl_stage}/base.img'"],
                _emit,
                cancel_event,
                proc_holder,
            )
            cur_base = f"{wsl_stage}/base.img"
        else:
            native_stage = Path(tempfile.mkdtemp(prefix=f"{stage_id}_"))
            cur_base = str(ref_img.resolve())

        built_base_wsl = cur_base
        built_base_native = cur_base
        use_recipe = _can_use_recipe(targets)
        local_override_host = Path(tempfile.mkdtemp(prefix=f"{stage_id}_local_")) / "gui_override.toml"
        write_local_override_toml(local_override_host, series, extras)
        local_override_wsl = win_to_wsl_path(local_override_host.resolve()) if mode == "wsl" else ""
        try:
            if use_recipe:
                _emit(
                    "Multi-country border-joined build: using osm2clarion --recipe with persistent store..."
                )
                recipe_entries: list[dict] = []
                if mode == "wsl":
                    store_wsl = f"{win_to_wsl_path(eff_cache_dir.resolve())}/o2c_store"
                    recipe_work = f"{wsl_stage}/recipe_work"
                    recipe_out = f"{wsl_stage}/recipe.img"
                    recipe_local_dir = f"{wsl_stage}/recipe_profiles"
                    subprocess.run(
                        ["wsl", "--", "bash", "-lc", f"mkdir -p '{store_wsl}' '{recipe_work}' '{recipe_local_dir}'"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, **_win_no_window_kwargs(),
                    )
                    for idx, (node, pbf_path) in enumerate(zip(targets, pbf_paths), start=1):
                        cur_step[0] = idx
                        iso2 = (node.iso2 or "").upper()
                        pbf_arg = win_to_wsl_path(pbf_path.resolve())
                        bundled_prof = bundled_profile_for(node.id) if series == "QY8" else None
                        if bundled_prof is not None:
                            profile_arg = win_to_wsl_path(bundled_prof)
                        else:
                            l_dir = f"{recipe_local_dir}/{idx}"
                            subprocess.run(
                                ["wsl", "--", "bash", "-lc", f"mkdir -p '{l_dir}'"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, **_win_no_window_kwargs(),
                            )
                            init_args = [
                                "init", "--card", built_base_wsl, "--country", o2c_country_query(node),
                                "--osm", pbf_arg, "--out", recipe_out,
                                "--local-dir", l_dir, "--yes", "--no-doctor",
                            ]
                            if iso2 in _ISO2_NUMERIC:
                                init_args += ["--iso", str(_ISO2_NUMERIC[iso2])]
                            _run_o2c_init(init_args)
                            pr = subprocess.run(
                                ["wsl", "--", "bash", "-lc", f"ls '{l_dir}'/*.profile.toml 2>/dev/null | head -n 1"],
                                capture_output=True, text=True, check=False, **_win_no_window_kwargs(),
                            )
                            profile_arg = pr.stdout.strip() or f"{l_dir}/{iso2.lower()}.profile.toml"
                        recipe_entries.append({
                            "profile": profile_arg,
                            "osm": pbf_arg,
                            "local": local_override_wsl,
                        })
                        step_work_dirs.append((node, pbf_path, recipe_work))
                    recipe_toml_host = local_override_host.parent / "recipe.toml"
                    recipe_toml_host.write_text(
                        generate_recipe_toml(built_base_wsl, store_wsl, recipe_entries), encoding="utf-8"
                    )
                    _run_o2c([
                        "--recipe", win_to_wsl_path(recipe_toml_host.resolve()),
                        "--out", recipe_out, "--work", recipe_work, "--no-doctor",
                    ])
                    built_base_wsl = recipe_out
                else:
                    assert native_stage is not None
                    store_dir = eff_cache_dir.resolve() / "o2c_store"
                    store_dir.mkdir(parents=True, exist_ok=True)
                    recipe_work_p = native_stage / "recipe_work"
                    recipe_out_p = native_stage / "recipe.img"
                    recipe_work_p.mkdir(parents=True, exist_ok=True)
                    for idx, (node, pbf_path) in enumerate(zip(targets, pbf_paths), start=1):
                        cur_step[0] = idx
                        iso2 = (node.iso2 or "").upper()
                        pbf_arg = str(pbf_path.resolve())
                        bundled_prof = bundled_profile_for(node.id) if series == "QY8" else None
                        if bundled_prof is not None:
                            profile_arg = str(bundled_prof)
                        else:
                            l_dir_p = native_stage / f"recipe_local_{idx}"
                            l_dir_p.mkdir(parents=True, exist_ok=True)
                            init_args = [
                                "init", "--card", built_base_native, "--country", o2c_country_query(node),
                                "--osm", pbf_arg, "--out", str(recipe_out_p),
                                "--local-dir", str(l_dir_p), "--yes", "--no-doctor",
                            ]
                            if iso2 in _ISO2_NUMERIC:
                                init_args += ["--iso", str(_ISO2_NUMERIC[iso2])]
                            _run_o2c_init(init_args)
                            gen_prof = _find_generated_profile(l_dir_p, iso2)
                            _inject_allow_failures(gen_prof)
                            profile_arg = str(gen_prof)
                        recipe_entries.append({
                            "profile": profile_arg,
                            "osm": pbf_arg,
                            "local": str(local_override_host),
                        })
                        step_work_dirs.append((node, pbf_path, str(recipe_work_p)))
                    recipe_toml_p = local_override_host.parent / "recipe.toml"
                    recipe_toml_p.write_text(
                        generate_recipe_toml(built_base_native, str(store_dir), recipe_entries), encoding="utf-8"
                    )
                    _run_o2c([
                        "--recipe", str(recipe_toml_p),
                        "--out", str(recipe_out_p), "--work", str(recipe_work_p), "--no-doctor",
                    ])
                    built_base_native = str(recipe_out_p)
            else:
                for idx, (node, pbf_path) in enumerate(zip(targets, pbf_paths), start=1):
                    cur_step[0] = idx
                    if cancel_event.is_set():
                        raise CancelledError("patch cancelled")
                    iso2 = (node.iso2 or "").upper()
                    if not iso2:
                        raise ValueError(f"region lacks ISO2 country code: {node.name}")

                    if mode == "wsl":
                        pbf_arg = win_to_wsl_path(pbf_path.resolve())
                        step_out = f"{wsl_stage}/step_{idx}.img"
                        work_arg = f"{wsl_stage}/work_{idx}"
                        local_arg = f"{wsl_stage}/local_{idx}"
                        subprocess.run(
                            ["wsl", "--", "bash", "-lc", f"mkdir -p '{work_arg}' '{local_arg}'"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            check=True,
                            **_win_no_window_kwargs(),
                        )
                        bundled_prof = bundled_profile_for(node.id) if series == "QY8" else None
                        if bundled_prof is not None:
                            profile_arg = win_to_wsl_path(bundled_prof)
                        else:
                            _emit(f"[{idx}/{len(targets)}] Generating osm2clarion profile for {node.name}...")
                            country_q = o2c_country_query(node)
                            init_args = [
                                "init", "--card", built_base_wsl, "--country", country_q,
                                "--osm", pbf_arg, "--out", step_out,
                                "--local-dir", local_arg, "--yes", "--no-doctor",
                            ]
                            if iso2 in _ISO2_NUMERIC:
                                init_args += ["--iso", str(_ISO2_NUMERIC[iso2])]
                            _run_o2c_init(init_args)
                            pr = subprocess.run(
                                ["wsl", "--", "bash", "-lc", f"ls '{local_arg}'/*.profile.toml 2>/dev/null | head -n 1"],
                                capture_output=True,
                                text=True,
                                check=False,
                                **_win_no_window_kwargs(),
                            )
                            profile_arg = pr.stdout.strip() or f"{local_arg}/{iso2.lower()}.profile.toml"
                            subprocess.run(
                                [
                                    "wsl", "--", "python3", "-c",
                                    "import pathlib, sys; p=pathlib.Path(sys.argv[1]); "
                                    "t=p.read_text(encoding='utf-8') if p.is_file() else ''; "
                                    "p.write_text(t.replace('[build]', '[build]\\n" + _DEFAULT_ALLOW_FAILURES.replace('"', '\\"') + "', 1), encoding='utf-8') "
                                    "if ('[build]' in t and 'check_allow_failures' not in t) else None",
                                    profile_arg,
                                ],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                check=False,
                                **_win_no_window_kwargs(),
                            )
                        _emit(f"[{idx}/{len(targets)}] Building {node.name} with osm2clarion...")
                        _run_o2c([
                            "--profile", profile_arg, "--base", built_base_wsl,
                            "--out", step_out, "--osm", pbf_arg,
                            "--local", local_override_wsl,
                            "--work", work_arg, "--no-doctor",
                        ])
                        built_base_wsl = step_out
                        step_work_dirs.append((node, pbf_path, work_arg))
                    else:
                        assert native_stage is not None
                        pbf_arg = str(pbf_path.resolve())
                        step_out = str(native_stage / f"step_{idx}.img")
                        work_dir = native_stage / f"work_{idx}"
                        local_dir = native_stage / f"local_{idx}"
                        work_dir.mkdir(parents=True, exist_ok=True)
                        local_dir.mkdir(parents=True, exist_ok=True)
                        bundled_prof = bundled_profile_for(node.id) if series == "QY8" else None
                        if bundled_prof is not None:
                            profile_arg = str(bundled_prof)
                        else:
                            _emit(f"[{idx}/{len(targets)}] Generating osm2clarion profile for {node.name}...")
                            country_q = o2c_country_query(node)
                            init_args = [
                                "init", "--card", built_base_native, "--country", country_q,
                                "--osm", pbf_arg, "--out", step_out,
                                "--local-dir", str(local_dir), "--yes", "--no-doctor",
                            ]
                            if iso2 in _ISO2_NUMERIC:
                                init_args += ["--iso", str(_ISO2_NUMERIC[iso2])]
                            _run_o2c_init(init_args)
                            gen_prof = _find_generated_profile(local_dir, iso2)
                            _inject_allow_failures(gen_prof)
                            profile_arg = str(gen_prof)
                        _emit(f"[{idx}/{len(targets)}] Building {node.name} with osm2clarion...")
                        _run_o2c([
                            "--profile", profile_arg, "--base", built_base_native,
                            "--out", step_out, "--osm", pbf_arg,
                            "--local", str(local_override_host),
                            "--work", str(work_dir), "--no-doctor",
                        ])
                        built_base_native = step_out
                        step_work_dirs.append((node, pbf_path, str(work_dir)))
        finally:
            shutil.rmtree(local_override_host.parent, ignore_errors=True)

        if cancel_event.is_set():
            raise CancelledError("patch cancelled")

        # Pack compact QY8 SD image (automatically syncs LBA 1 CLARION ID MBR).
        overlay_arg: Path | None = None
        overlay_tmp: Path | None = None
        stock_tmps: list[Path] = []
        try:
            if has_extras:
                cand_overlay = Path(os.environ["OSM2LEAF_OVERLAY_DIR"]) if os.environ.get("OSM2LEAF_OVERLAY_DIR") else None
                if cand_overlay is not None and cand_overlay.is_dir():
                    overlay_arg = cand_overlay
                    _emit(f"Applying extras overlay from {overlay_arg}")
                elif extras_backend["mode"] in ("rust", "rust-wsl"):
                    overlay_tmp = Path(tempfile.mkdtemp(prefix=f"{stage_id}_extras_"))
                    ran_any = False
                    seen_ordinals: set[int] = set()
                    for ex_idx, (node, pbf_path, work_ref) in enumerate(step_work_dirs, start=1):
                        cur_step[0] = ex_idx
                        iso2 = (node.iso2 or "").upper()
                        if iso2 not in qy8_map_pack.COUNTRIES:
                            continue
                        country_spec = qy8_map_pack.COUNTRIES[iso2]
                        country_num = country_spec.ordinal
                        already_built_ord = country_num in seen_ordinals
                        seen_ordinals.add(country_num)
                        if os.environ.get("OSM2LEAF_STOCK_DIR") and len(step_work_dirs) == 1:
                            stock_dir = Path(os.environ["OSM2LEAF_STOCK_DIR"])
                            extracted_stock: dict[str, str] = {}
                        else:
                            s_tmp = Path(tempfile.mkdtemp(prefix=f"{stage_id}_stock_{country_num:03d}_{ex_idx}_"))
                            stock_tmps.append(s_tmp)
                            _emit(f"Extracting stock REFER001/REFER002 files for country {country_num:03d} ({node.name})...")
                            extracted_stock = extract_stock_extras_from_image(ref_img, country_num, s_tmp)
                            stock_dir = s_tmp
                        # Accumulate COORD001.DAT across multiple countries.
                        prev_coord = overlay_tmp / "REFER002" / "COORD001.DAT"
                        if prev_coord.is_file():
                            shutil.copy2(prev_coord, stock_dir / "coord_stock.DAT")
                        # When a second region shares the same country ordinal (e.g. Portugal + Azores),
                        # chain from the previous pass's rebuilt outputs so both regions merge cleanly.
                        if already_built_ord:
                            import struct as _struct
                            import zlib as _zlib

                            chain_map = {
                                f"REFER002/POINT{country_num:03d}.DAT": "ev_stock.DAT",
                                f"REFER001/ZCODE{country_num:03d}.DAT.cmp": "zcode_stock.cmp",
                                f"REFER001/ZCODE{country_num:03d}.DAT.ind": "zcode_stock.ind",
                                f"REFER001/FRWAY{country_num:03d}.DAT.cmp": "frway_stock.cmp",
                                f"REFER001/FRWAY{country_num:03d}.DAT.ind": "frway_stock.ind",
                                f"REFER001/POINT{country_num:03d}.DAT.cmp": "point_stock.cmp",
                                f"REFER001/POINT{country_num:03d}.DAT.ind": "point_stock.ind",
                            }
                            for rel_ov, dst_nm in chain_map.items():
                                ov_f = overlay_tmp / rel_ov
                                if ov_f.is_file():
                                    shutil.copy2(ov_f, stock_dir / dst_nm)
                            pcmp = stock_dir / "point_stock.cmp"
                            pind = stock_dir / "point_stock.ind"
                            if pcmp.is_file() and pind.is_file():
                                ind_b = pind.read_bytes()
                                cmp_b = pcmp.read_bytes()
                                if len(ind_b) >= 16:
                                    n_blk = _struct.unpack_from("<I", ind_b, 8)[0]
                                    offs = list(_struct.unpack_from(f"<{n_blk}I", ind_b, 16)) + [len(cmp_b)]
                                    (stock_dir / "point_stock.DAT").write_bytes(
                                        b"".join(_zlib.decompress(cmp_b[offs[i] : offs[i + 1]]) for i in range(n_blk))
                                    )
                        flags: list[str] = [
                            "--country-num", str(country_num),
                            "--house-mode", extras.house_mode,
                            "--adm-lang", "0",
                            "--refs", frway_refs_for(iso2),
                        ]
                        if extras.ev and (stock_dir / "ev_stock.DAT").is_file() and (stock_dir / "coord_stock.DAT").is_file():
                            flags.append("--ev")
                        if extras.zcode and (stock_dir / "zcode_stock.cmp").is_file():
                            flags.append("--zcode")
                        if extras.frway and (stock_dir / "frway_stock.cmp").is_file():
                            flags.append("--frway")
                        if extras.poi and (stock_dir / "point_stock.DAT").is_file():
                            flags.append("--poi")
                        tpl_host = Path(extracted_stock["template.DAT"]) if "template.DAT" in extracted_stock else (stock_dir / "template.DAT")
                        has_work = any(f in flags for f in ("--ev", "--zcode", "--frway", "--poi")) or extras.house_mode != "off"
                        if not (has_work and (stock_dir / "point_stock.DAT").is_file()):
                            continue
                        extra_bb = _TARGET_EXTRA_BBOXES.get(node.id.strip().lower())
                        if extra_bb is None and is_subregion_node(node):
                            extra_bb = read_pbf_bbox(pbf_path)
                        c_lat0, c_lat1, c_lon0, c_lon1 = extra_bb if extra_bb is not None else country_spec.bbox
                        bbox_arg = f"{c_lon0},{c_lat0},{c_lon1},{c_lat1}"
                        flags.append(f"--bbox={bbox_arg}")
                        if extras_backend["mode"] == "rust-wsl":
                            extra_paths: list[str] = []
                            if tpl_host.is_file():
                                extra_paths += ["--template", win_to_wsl_path(tpl_host.resolve())]
                            if mode == "wsl":
                                probe = subprocess.run(
                                    [
                                        "wsl", "--", "bash", "-lc",
                                        f"ls '{work_ref}'/*.shapes.json 2>/dev/null || true",
                                    ],
                                    capture_output=True,
                                    text=True,
                                    check=False,
                                    **_win_no_window_kwargs(),
                                )
                                wsl_tiles: list[str] = []
                                wsl_shapes: list[str] = []
                                for sp_str in (ln.strip() for ln in probe.stdout.splitlines() if ln.strip()):
                                    stem = Path(sp_str).name[: -len(".shapes.json")]
                                    wsl_shapes.append(sp_str)
                                    wsl_tiles.append(f"{work_ref}/MAPAL001/{stem}.DAT")
                                if wsl_tiles:
                                    extra_paths += ["--tiles", *wsl_tiles, "--shapes", *wsl_shapes]
                                b_probe = subprocess.run(
                                    [
                                        "wsl", "--", "bash", "-lc",
                                        f"test -f '{work_ref}/area_boundary.wkb' && echo '{work_ref}/area_boundary.wkb' || (test -f '{work_ref}/icons/boundary.wkb' && echo '{work_ref}/icons/boundary.wkb' || (test -f '{work_ref}/bg-inside.wkb' && echo '{work_ref}/bg-inside.wkb' || true))",
                                    ],
                                    capture_output=True,
                                    text=True,
                                    check=False,
                                    **_win_no_window_kwargs(),
                                )
                                b_wsl = b_probe.stdout.strip().splitlines()[0].strip() if b_probe.stdout.strip() else ""
                                if b_wsl:
                                    extra_paths += ["--boundary", b_wsl]
                            cmd = [
                                "wsl", "--", extras_backend["exe"], "all",
                                "--stock-dir", win_to_wsl_path(stock_dir.resolve()),
                                "--pbf", win_to_wsl_path(pbf_path.resolve()),
                                "--out-dir", win_to_wsl_path(overlay_tmp.resolve()),
                                *extra_paths,
                                *flags,
                            ]
                        else:
                            extra_paths = []
                            if tpl_host.is_file():
                                extra_paths += ["--template", str(tpl_host.resolve())]
                            tiles_found, shapes_found, bnd_found = _discover_o2c_extras_inputs(Path(work_ref))
                            if tiles_found:
                                extra_paths += ["--tiles", *(str(p) for p in tiles_found)]
                            if shapes_found:
                                extra_paths += ["--shapes", *(str(p) for p in shapes_found)]
                            if bnd_found is not None:
                                extra_paths += ["--boundary", str(bnd_found)]
                            cmd = [
                                extras_backend["exe"], "all",
                                "--stock-dir", str(stock_dir.resolve()),
                                "--pbf", str(pbf_path.resolve()),
                                "--out-dir", str(overlay_tmp.resolve()),
                                *extra_paths,
                                *flags,
                            ]
                        _emit(f"Building selected extras with Rust ({node.name}: {' '.join(flags)})...")
                        _stream_subprocess(cmd, _emit, cancel_event, proc_holder)
                        ran_any = True
                    if ran_any:
                        overlay_arg = overlay_tmp
                else:
                    _emit(
                        f"Extras selected (EV={int(extras.ev)} POI={int(extras.poi)} "
                        f"FRWAY={int(extras.frway)} ZCODE={int(extras.zcode)} "
                        f"HOUSE={extras.house_mode}); backend={extras_backend['mode']}"
                    )

            if series == "QY7" or eff_mode == "full":
                out_img.parent.mkdir(parents=True, exist_ok=True)
                if mode == "wsl":
                    _stream_subprocess(
                        ["wsl", "--", "bash", "-lc", f"cp '{built_base_wsl}' '{win_to_wsl_path(out_img.resolve())}'"],
                        _emit,
                        cancel_event,
                        proc_holder,
                    )
                else:
                    shutil.copy2(built_base_native, out_img)
                if series == "QY8" and overlay_arg is not None:
                    apply_overlay_to_full_qy8_card(out_img, overlay_arg, backend, _emit, cancel_event, proc_holder)
                pack_res = {
                    "output_bytes": out_img.stat().st_size,
                    "output_mode": "full",
                    "series": series,
                    "cache_hit": False,
                    "cache_key": None,
                }
            else:
                _emit(f"Packing compact QY8 SD image ({', '.join(supported_codes)})...")
                if mode == "wsl":
                    pack_in_path = Path(tempfile.mkdtemp(prefix=f"{stage_id}_host_")) / "merged.img"
                    try:
                        _stream_subprocess(
                            ["wsl", "--", "bash", "-lc", f"cp '{built_base_wsl}' '{win_to_wsl_path(pack_in_path)}'"],
                            _emit,
                            cancel_event,
                            proc_holder,
                        )
                        pack_res = qy8_map_pack.pack_image(
                            pack_in_path,
                            out_img,
                            countries,
                            speech_dirs,
                            overlay_dir=overlay_arg,
                            extra_bboxes=extra_bboxes,
                        )
                        if extras.use_build_cache and cache_key is not None:
                            _emit(f"Saving fleet build cache ({cache_key})...")
                            try:
                                save_build_cache(
                                    eff_cache_dir,
                                    cache_key,
                                    pack_in_path,
                                    countries,
                                    overlay_arg,
                                    {"base_db_info": ref_info.get("db_info"), "countries": supported_codes},
                                    extra_bboxes=extra_bboxes,
                                )
                            except Exception as cache_exc:
                                _emit(f"Warning: could not save build cache: {cache_exc}")
                    finally:
                        shutil.rmtree(pack_in_path.parent, ignore_errors=True)
                else:
                    built_native_path = Path(built_base_native)
                    pack_res = qy8_map_pack.pack_image(
                        built_native_path,
                        out_img,
                        countries,
                        speech_dirs,
                        overlay_dir=overlay_arg,
                        extra_bboxes=extra_bboxes,
                    )
                    if extras.use_build_cache and cache_key is not None:
                        _emit(f"Saving fleet build cache ({cache_key})...")
                        try:
                            save_build_cache(
                                eff_cache_dir,
                                cache_key,
                                built_native_path,
                                countries,
                                overlay_arg,
                                {"base_db_info": ref_info.get("db_info"), "countries": supported_codes},
                                extra_bboxes=extra_bboxes,
                            )
                        except Exception as cache_exc:
                            _emit(f"Warning: could not save build cache: {cache_exc}")
                pack_res["cache_hit"] = False
                pack_res["cache_key"] = cache_key
        finally:
            if overlay_tmp is not None:
                shutil.rmtree(overlay_tmp, ignore_errors=True)
            for s_tmp in stock_tmps:
                shutil.rmtree(s_tmp, ignore_errors=True)

        _emit(
            f"Done — wrote {out_img.name} ({_fmt_bytes(pack_res['output_bytes'])})"
        )
        return pack_res
    finally:
        if mode == "wsl":
            subprocess.run(
                ["wsl", "--", "rm", "-rf", wsl_stage],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                **_win_no_window_kwargs(),
            )
        elif native_stage is not None:
            shutil.rmtree(native_stage, ignore_errors=True)


# ---------------------------------------------------------------------------
# Branded responsive PySide6 (Qt 6) GUI (EN/PT, settings, EULA & Fleet Cache)
# ---------------------------------------------------------------------------

def _qt_amp(text: str) -> str:
    """Escape literal ampersands so Qt widgets don't turn them into mnemonics."""
    return text.replace("&", "&&")


def _build_qt_stylesheet(*, dark: bool) -> str:
    """Return a clean, palette-aware QSS stylesheet harmonized with OpenCARWINGS."""
    if dark:
        win_bg = "#1b1e24"
        card_bg = "#252932"
        card_border = "#383f4d"
        input_bg = "#1b1f27"
        alt_row = "#20252f"
        text = "#eef2f7"
        muted = "#9aa5b5"
        subtle_bg = "#2e3440"
        btn_bg = "#303642"
        btn_hover = "#3a4252"
        btn_border = "#444d5e"
        log_bg = "#15181f"
        log_fg = "#d7e0ec"
        prog_bg = "#1b1f27"
        splitter_fg = "#3a4252"
    else:
        win_bg = "#f2f5f9"
        card_bg = "#ffffff"
        card_border = "#d9e0ea"
        input_bg = "#ffffff"
        alt_row = "#f4f7fb"
        text = "#1a2433"
        muted = "#556478"
        subtle_bg = "#f4f7fb"
        btn_bg = "#f3f6fa"
        btn_hover = "#e6ecf4"
        btn_border = "#c5cfdc"
        log_bg = "#f8fafc"
        log_fg = "#1e293b"
        prog_bg = "#e9eef5"
        splitter_fg = "#cfd8e3"

    return f"""
    QMainWindow, QDialog {{
        background-color: {win_bg};
        color: {text};
    }}
    QGroupBox {{
        background-color: {card_bg};
        border: 1px solid {card_border};
        border-radius: 8px;
        margin-top: 9px;
        padding: 8px 10px 6px 10px;
        font-weight: 600;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        subcontrol-position: top left;
        left: 10px;
        padding: 0 6px;
        background-color: {win_bg};
        border-radius: 3px;
        color: {text};
    }}
    QLabel {{
        background: transparent;
        color: {text};
    }}
    QLabel#subtitleLabel {{
        color: {muted};
        font-weight: 400;
    }}
    QLabel#hintLabel {{
        color: {muted};
        font-weight: 400;
    }}
    QLabel#summaryLabel {{
        color: {muted};
        font-weight: 400;
    }}
    QLabel#cacheHitBadge {{
        background-color: {"#173a25" if dark else "#e6f6ec"};
        color: {"#7ae09d" if dark else "#146c32"};
        border: 1px solid {"#26663d" if dark else "#9ad7ae"};
        border-radius: 10px;
        padding: 2px 9px;
        font-weight: 600;
    }}
    QLabel#badgeStock {{
        color: {"#7ae09d" if dark else "#146c32"};
        font-weight: 600;
    }}
    QLabel#badgeCompact {{
        color: {"#f6c166" if dark else "#9a5b00"};
        font-weight: 600;
    }}
    QLabel#badgeInvalid {{
        color: {"#ff8080" if dark else "#b00020"};
        font-weight: 600;
    }}
    QLineEdit, QComboBox, QTreeWidget, QPlainTextEdit {{
        background-color: {input_bg};
        color: {text};
        border: 1px solid {card_border};
        border-radius: 5px;
        padding: 3px 6px;
        selection-background-color: #1f509a;
        selection-color: #ffffff;
    }}
    QLineEdit:focus, QComboBox:focus, QTreeWidget:focus {{
        border: 1px solid #1f509a;
    }}
    QTreeWidget {{
        padding: 2px;
        alternate-background-color: {alt_row};
    }}
    QTreeWidget::item {{
        padding: 3px 4px;
    }}
    QTreeWidget::item:selected {{
        background-color: #1f509a;
        color: #ffffff;
    }}
    QTreeWidget::indicator:unchecked {{
        background-color: {input_bg};
        border: 1px solid {"#6b778c" if dark else "#8c9ab0"};
        border-radius: 3px;
    }}
    QTreeWidget::indicator:unchecked:hover {{
        border-color: #1f509a;
    }}
    QPlainTextEdit#logBox {{
        background-color: {log_bg};
        color: {log_fg};
        border: 1px solid {card_border};
        border-radius: 5px;
        padding: 4px 6px;
    }}
    QPushButton {{
        background-color: {btn_bg};
        color: {text};
        border: 1px solid {btn_border};
        border-radius: 6px;
        padding: 5px 12px;
        font-weight: 500;
    }}
    QPushButton:hover:enabled {{
        background-color: {btn_hover};
        border-color: #558fb8;
    }}
    QPushButton:disabled {{
        color: {muted};
        background-color: {subtle_bg};
        border-color: {card_border};
    }}
    QPushButton#primaryButton {{
        background-color: #1f509a;
        color: #ffffff;
        border: 1px solid #163e7a;
        font-weight: 600;
        padding: 6px 16px;
    }}
    QPushButton#primaryButton:hover:enabled {{
        background-color: #1a4585;
    }}
    QPushButton#primaryButton:pressed:enabled {{
        background-color: #14366b;
    }}
    QPushButton#primaryButton:disabled {{
        background-color: {"#2a3548" if dark else "#b5c4d8"};
        border-color: {"#2a3548" if dark else "#b5c4d8"};
        color: {"#7e8b9f" if dark else "#f1f5f9"};
    }}
    QProgressBar {{
        background-color: {prog_bg};
        border: 1px solid {card_border};
        border-radius: 6px;
        min-height: 16px;
        max-height: 18px;
        text-align: center;
    }}
    QProgressBar::chunk {{
        background-color: #1f509a;
        border-radius: 5px;
    }}
    QCheckBox {{
        color: {text};
        spacing: 6px;
    }}
    QSplitter::handle:vertical {{
        height: 6px;
        margin: 1px 40px;
        border-radius: 3px;
        background-color: {splitter_fg};
    }}
    QSplitter::handle:vertical:hover {{
        background-color: #558fb8;
    }}
    QScrollBar:vertical {{
        background: {"#1b1f27" if dark else "#eef2f7"};
        width: 11px;
        margin: 0px;
        border: none;
        border-radius: 5px;
    }}
    QScrollBar::handle:vertical {{
        background: {"#434c5e" if dark else "#c1cbd8"};
        min-height: 24px;
        margin: 2px;
        border-radius: 3px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {"#5a677f" if dark else "#9aa8bc"};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
        background: none;
        border: none;
    }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
        background: none;
    }}
    QScrollBar:horizontal {{
        background: {"#1b1f27" if dark else "#eef2f7"};
        height: 11px;
        margin: 0px;
        border: none;
        border-radius: 5px;
    }}
    QScrollBar::handle:horizontal {{
        background: {"#434c5e" if dark else "#c1cbd8"};
        min-width: 24px;
        margin: 2px;
        border-radius: 3px;
    }}
    QScrollBar::handle:horizontal:hover {{
        background: {"#5a677f" if dark else "#9aa8bc"};
    }}
    QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{
        width: 0px;
        background: none;
        border: none;
    }}
    QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
        background: none;
    }}
    """


def _run_gui() -> int:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Qt, Signal

    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "OSM2Leaf.QY8MapBuilder.1"
            )
        except Exception:
            pass

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("OSM2Leaf QY8 Map Builder")
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("OSM2Leaf")

    is_dark = app.palette().color(QtGui.QPalette.ColorRole.Window).lightness() < 128
    app.setStyleSheet(_build_qt_stylesheet(dark=is_dark))

    ico_path = resource_path("assets", "osm2leaf.ico")
    png_path = resource_path("assets", "osm2leaf.png")
    app_icon = QtGui.QIcon()
    if ico_path.is_file():
        app_icon.addFile(str(ico_path))
    if png_path.is_file():
        app_icon.addFile(str(png_path))
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    logo_pixmap = QtGui.QPixmap(str(png_path)) if png_path.is_file() else QtGui.QPixmap()

    class _UiBridge(QtCore.QObject):
        status = Signal(str)
        progress = Signal(float)
        busy = Signal(bool)
        ref_ok = Signal(dict)
        ref_err = Signal(str)
        catalog_ready = Signal(object)
        refresh_cache = Signal()
        update_summary = Signal()
        patch_done = Signal(str, str, str)

    class MapBuilderWindow(QtWidgets.QMainWindow):
        def __init__(self) -> None:
            super().__init__()
            self.cache_dir = default_cache_dir()
            self.settings = load_settings(self.cache_dir)
            self.lang: str = self.settings["language"]

            self.setWindowTitle(self._t("win_title"))
            if not app_icon.isNull():
                self.setWindowIcon(app_icon)
            self.setMinimumSize(760, 620)
            self._apply_initial_geometry()

            self.catalog = build_fallback_catalog()
            self.selection = SelectionState(self.catalog)
            self.dropdown_open = True
            self.ref_info: dict | None = None
            self.busy = False
            self.cancel_event = threading.Event()
            self.proc_holder: list = []
            self.last_output_path: Path | None = None
            self._job_start_time: float | None = None
            self._last_log_was_dl_pct = False
            self._installed_backend_cache: dict | None = None
            self._installed_backend_probed = False
            self._populating_tree = False
            self._tree_items: dict[str, QtWidgets.QTreeWidgetItem] = {}

            self.bridge = _UiBridge(self)
            self.bridge.status.connect(self._apply_status)
            self.bridge.progress.connect(self._apply_progress)
            self.bridge.busy.connect(self._apply_busy)
            self.bridge.ref_ok.connect(self._apply_ref_ok)
            self.bridge.ref_err.connect(self._apply_ref_err)
            self.bridge.catalog_ready.connect(self._apply_catalog)
            self.bridge.refresh_cache.connect(self._apply_cache_label)
            self.bridge.update_summary.connect(self._update_selection_summary)
            self.bridge.patch_done.connect(self._apply_patch_done)

            self._elapsed_timer = QtCore.QTimer(self)
            self._elapsed_timer.setInterval(1000)
            self._elapsed_timer.timeout.connect(self._tick_elapsed)

            self._build_ui()
            self._apply_settings_to_widgets()
            self._populate_tree()
            self._apply_cache_label()
            self._update_selection_summary()
            self._start_catalog_refresh()

            last_ref = self.settings.get("last_ref_img") or ""
            if last_ref and Path(last_ref).is_file():
                self.ref_edit.setText(last_ref)
                self._inspect_ref_async(Path(last_ref))

        def _t(self, key: str, **kwargs) -> str:
            return tr(self.lang, key, **kwargs)

        def _apply_initial_geometry(self) -> None:
            screen = app.primaryScreen()
            avail = screen.availableGeometry() if screen is not None else QtCore.QRect(0, 0, 1280, 800)
            geom = str(self.settings.get("window_geometry") or "940x740")
            m = re.match(r"^(\d+)x(\d+)", geom.strip())
            if m:
                gw = max(760, min(int(m.group(1)), avail.width() - 32))
                gh = max(620, min(int(m.group(2)), avail.height() - 48))
            else:
                gw = min(940, avail.width() - 32)
                gh = min(740, avail.height() - 48)
            self.resize(gw, gh)
            self.move(
                avail.x() + max(0, (avail.width() - gw) // 2),
                avail.y() + max(0, (avail.height() - gh) // 2),
            )

        def _current_settings(self) -> dict:
            return {
                "language": self.lang,
                "last_ref_img": self.ref_edit.text().strip(),
                "last_out_dir": self.settings.get("last_out_dir", ""),
                "opt_ev": bool(self.chk_ev.isChecked()),
                "opt_poi": bool(self.chk_poi.isChecked()),
                "opt_frway": bool(self.chk_frway.isChecked()),
                "opt_zcode": bool(self.chk_zcode.isChecked()),
                "opt_cameras": bool(self.chk_cameras.isChecked()),
                "opt_map_icons": bool(self.chk_map_icons.isChecked()),
                "opt_house": str(self.house_combo.currentText() or "cities"),
                "opt_output_mode": str(self.output_mode_combo.currentData() or "compact"),
                "cws_url": self.cws_url_edit.text().strip(),
                "opt_all_drivable": bool(self.chk_all_drivable.isChecked()),
                "opt_use_cache": bool(self.chk_use_cache.isChecked()),
                "eula_accepted_version": int(self.settings.get("eula_accepted_version", 0)),
                "window_geometry": f"{self.width()}x{self.height()}",
            }

        def _persist_settings(self) -> None:
            self.settings = self._current_settings()
            try:
                save_settings(self.cache_dir, self.settings)
            except OSError:
                pass

        def _build_ui(self) -> None:
            central = QtWidgets.QWidget(self)
            self.setCentralWidget(central)
            outer = QtWidgets.QVBoxLayout(central)
            outer.setContentsMargins(10, 8, 10, 8)
            outer.setSpacing(6)

            # 0. Branded header bar
            header = QtWidgets.QHBoxLayout()
            header.setSpacing(10)
            if not logo_pixmap.isNull():
                logo_lbl = QtWidgets.QLabel()
                logo_lbl.setPixmap(
                    logo_pixmap.scaled(42, 42, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
                logo_lbl.setFixedSize(44, 44)
                header.addWidget(logo_lbl)

            title_col = QtWidgets.QVBoxLayout()
            title_col.setSpacing(1)
            title_lbl = QtWidgets.QLabel(self._t("win_title"))
            title_font = QtGui.QFont(title_lbl.font())
            title_font.setPointSize(14)
            title_font.setBold(True)
            title_lbl.setFont(title_font)
            title_col.addWidget(title_lbl)

            self.subtitle_lbl = QtWidgets.QLabel(self._t("subtitle", ver=APP_VERSION))
            self.subtitle_lbl.setObjectName("subtitleLabel")
            sub_font = QtGui.QFont(self.subtitle_lbl.font())
            sub_font.setPointSize(8)
            self.subtitle_lbl.setFont(sub_font)
            title_col.addWidget(self.subtitle_lbl)
            header.addLayout(title_col, 1)

            self.about_btn = QtWidgets.QPushButton(self._t("btn_about"))
            self.about_btn.clicked.connect(self._show_about_dialog)
            header.addWidget(self.about_btn)
            outer.addLayout(header)

            # 1. Reference SD Image
            self.ref_group = QtWidgets.QGroupBox(_qt_amp(self._t("frame_ref")))
            self.ref_group.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed
            )
            ref_lay = QtWidgets.QVBoxLayout(self.ref_group)
            ref_lay.setSpacing(5)
            ref_row = QtWidgets.QHBoxLayout()
            ref_row.setSpacing(8)
            self.ref_path_lbl = QtWidgets.QLabel(self._t("lbl_img_path"))
            ref_row.addWidget(self.ref_path_lbl)
            self.ref_edit = QtWidgets.QLineEdit()
            self.ref_edit.setPlaceholderText("SD_navi_stock_backup.img")
            self.ref_edit.editingFinished.connect(self._on_ref_edit_finished)
            ref_row.addWidget(self.ref_edit, 1)
            self.browse_btn = QtWidgets.QPushButton(self._t("btn_browse"))
            self.browse_btn.clicked.connect(self._on_browse)
            ref_row.addWidget(self.browse_btn)
            ref_lay.addLayout(ref_row)

            self.ref_badge_lbl = QtWidgets.QLabel(self._t("ref_none"))
            self.ref_badge_lbl.setObjectName("hintLabel")
            self.ref_badge_lbl.setWordWrap(True)
            ref_lay.addWidget(self.ref_badge_lbl)
            outer.addWidget(self.ref_group)

            # Responsive vertical splitter between Map Selection and Options+Progress
            self.splitter = QtWidgets.QSplitter(Qt.Orientation.Vertical)
            self.splitter.setChildrenCollapsible(False)

            # 2. OpenStreetMap (OSM) Map Selection
            self.map_group = QtWidgets.QGroupBox(_qt_amp(self._t("frame_map")))
            map_lay = QtWidgets.QVBoxLayout(self.map_group)
            map_lay.setSpacing(6)

            filter_row = QtWidgets.QHBoxLayout()
            filter_row.setSpacing(6)
            self.sel_map_lbl = QtWidgets.QLabel(self._t("lbl_select_map"))
            filter_row.addWidget(self.sel_map_lbl)
            self.filter_edit = QtWidgets.QLineEdit()
            self.filter_edit.setPlaceholderText(self._t("filter_placeholder"))
            self.filter_edit.setClearButtonEnabled(True)
            self.filter_edit.textChanged.connect(self._on_filter_change)
            filter_row.addWidget(self.filter_edit, 1)

            self.clear_sel_btn = QtWidgets.QPushButton(self._t("btn_clear_sel"))
            self.clear_sel_btn.clicked.connect(self._on_clear_selection)
            filter_row.addWidget(self.clear_sel_btn)

            self.toggle_btn = QtWidgets.QPushButton("▲")
            self.toggle_btn.setFixedWidth(34)
            self.toggle_btn.clicked.connect(self._toggle_dropdown)
            filter_row.addWidget(self.toggle_btn)
            map_lay.addLayout(filter_row)

            self.tree = QtWidgets.QTreeWidget()
            self.tree.setHeaderHidden(True)
            self.tree.setUniformRowHeights(True)
            self.tree.setAlternatingRowColors(True)
            self.tree.setMinimumHeight(76)
            self.tree.itemChanged.connect(self._on_tree_item_changed)
            map_lay.addWidget(self.tree, 1)

            summary_row = QtWidgets.QHBoxLayout()
            summary_row.setSpacing(8)
            self.sel_summary_lbl = QtWidgets.QLabel(self._t("sel_none"))
            self.sel_summary_lbl.setObjectName("summaryLabel")
            self.sel_summary_lbl.setWordWrap(True)
            summary_row.addWidget(self.sel_summary_lbl, 1)

            self.cache_hit_lbl = QtWidgets.QLabel("")
            self.cache_hit_lbl.setObjectName("cacheHitBadge")
            self.cache_hit_lbl.setVisible(False)
            summary_row.addWidget(self.cache_hit_lbl)
            map_lay.addLayout(summary_row)

            self.splitter.addWidget(self.map_group)

            # Bottom pane container: Options + Progress & Activity Log
            lower_pane = QtWidgets.QWidget()
            lower_lay = QtWidgets.QVBoxLayout(lower_pane)
            lower_lay.setContentsMargins(0, 0, 0, 0)
            lower_lay.setSpacing(8)

            # 3. Map Options & Extras (responsive grid — never squished vertically)
            self.extras_group = QtWidgets.QGroupBox(_qt_amp(self._t("frame_opts")))
            self.extras_group.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed
            )
            opts_lay = QtWidgets.QVBoxLayout(self.extras_group)
            opts_lay.setSpacing(3)
            opts_lay.setContentsMargins(4, 2, 4, 2)

            checks_grid = QtWidgets.QGridLayout()
            checks_grid.setHorizontalSpacing(14)
            checks_grid.setVerticalSpacing(3)
            self.chk_ev = QtWidgets.QCheckBox(_qt_amp(self._t("opt_ev")))
            self.chk_poi = QtWidgets.QCheckBox(_qt_amp(self._t("opt_poi")))
            self.chk_frway = QtWidgets.QCheckBox(_qt_amp(self._t("opt_frway")))
            self.chk_zcode = QtWidgets.QCheckBox(_qt_amp(self._t("opt_zcode")))
            self.chk_cameras = QtWidgets.QCheckBox(_qt_amp(self._t("opt_cameras")))
            self.chk_map_icons = QtWidgets.QCheckBox(_qt_amp(self._t("opt_map_icons")))
            checks_grid.addWidget(self.chk_ev, 0, 0)
            checks_grid.addWidget(self.chk_poi, 0, 1)
            checks_grid.addWidget(self.chk_frway, 0, 2)
            checks_grid.addWidget(self.chk_zcode, 1, 0)
            checks_grid.addWidget(self.chk_cameras, 1, 1)
            checks_grid.addWidget(self.chk_map_icons, 1, 2)
            checks_grid.setColumnStretch(3, 1)
            opts_lay.addLayout(checks_grid)

            house_row = QtWidgets.QHBoxLayout()
            house_row.setSpacing(8)
            self.lbl_buildings = QtWidgets.QLabel(self._t("lbl_buildings"))
            house_row.addWidget(self.lbl_buildings)
            self.house_combo = QtWidgets.QComboBox()
            self.house_combo.addItems(["off", "cities", "full"])
            self.house_combo.setMinimumWidth(84)
            house_row.addWidget(self.house_combo)
            self.lbl_buildings_hint = QtWidgets.QLabel(self._t("buildings_hint"))
            self.lbl_buildings_hint.setObjectName("hintLabel")
            house_row.addWidget(self.lbl_buildings_hint)
            house_row.addStretch(1)
            self.lbl_output_mode = QtWidgets.QLabel(self._t("lbl_output_mode"))
            house_row.addWidget(self.lbl_output_mode)
            self.output_mode_combo = QtWidgets.QComboBox()
            self.output_mode_combo.addItem(self._t("output_compact"), "compact")
            self.output_mode_combo.addItem(self._t("output_full"), "full")
            self.output_mode_combo.setMinimumWidth(168)
            house_row.addWidget(self.output_mode_combo)
            opts_lay.addLayout(house_row)

            cws_row = QtWidgets.QHBoxLayout()
            cws_row.setSpacing(8)
            self.lbl_cws_url = QtWidgets.QLabel(self._t("lbl_cws_url"))
            cws_row.addWidget(self.lbl_cws_url)
            self.cws_url_edit = QtWidgets.QLineEdit()
            self.cws_url_edit.setPlaceholderText(self._t("cws_placeholder"))
            self.cws_url_edit.setClearButtonEnabled(True)
            cws_row.addWidget(self.cws_url_edit, 1)
            opts_lay.addLayout(cws_row)

            fleet_grid = QtWidgets.QGridLayout()
            fleet_grid.setHorizontalSpacing(12)
            fleet_grid.setVerticalSpacing(4)
            self.chk_all_drivable = QtWidgets.QCheckBox(_qt_amp(self._t("opt_all_drivable")))
            self.chk_use_cache = QtWidgets.QCheckBox(_qt_amp(self._t("opt_use_cache")))
            fleet_grid.addWidget(self.chk_all_drivable, 0, 0)
            fleet_grid.addWidget(self.chk_use_cache, 0, 1, 1, 2)
            self.cache_lbl = QtWidgets.QLabel(self._t("cache_empty"))
            self.cache_lbl.setObjectName("hintLabel")
            self.cache_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.clear_cache_btn = QtWidgets.QPushButton(_qt_amp(self._t("btn_clear_cache")))
            self.clear_cache_btn.clicked.connect(self._on_clear_cache)
            fleet_grid.addWidget(self.cache_lbl, 1, 0, 1, 2)
            fleet_grid.addWidget(self.clear_cache_btn, 1, 2)
            fleet_grid.setColumnStretch(0, 1)
            fleet_grid.setColumnStretch(1, 1)
            opts_lay.addLayout(fleet_grid)

            lower_lay.addWidget(self.extras_group)

            # 4. Progress & Activity Log (Open Log & Clear intentionally removed)
            self.prog_group = QtWidgets.QGroupBox(_qt_amp(self._t("frame_prog")))
            prog_lay = QtWidgets.QVBoxLayout(self.prog_group)
            prog_lay.setSpacing(6)

            prog_top = QtWidgets.QHBoxLayout()
            prog_top.setSpacing(8)
            self.progress_bar = QtWidgets.QProgressBar()
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(0)
            self.progress_bar.setTextVisible(False)
            prog_top.addWidget(self.progress_bar, 1)

            self.pct_lbl = QtWidgets.QLabel("0%")
            self.pct_lbl.setFixedWidth(40)
            self.pct_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            prog_top.addWidget(self.pct_lbl)

            self.elapsed_lbl = QtWidgets.QLabel("00:00")
            self.elapsed_lbl.setObjectName("hintLabel")
            self.elapsed_lbl.setFixedWidth(56)
            self.elapsed_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            prog_top.addWidget(self.elapsed_lbl)

            self.open_out_btn = QtWidgets.QPushButton(self._t("btn_open_out"))
            self.open_out_btn.setEnabled(False)
            self.open_out_btn.clicked.connect(self._on_open_output)
            prog_top.addWidget(self.open_out_btn)
            prog_lay.addLayout(prog_top)

            self.log_text = QtWidgets.QPlainTextEdit()
            self.log_text.setObjectName("logBox")
            self.log_text.setReadOnly(True)
            self.log_text.setMaximumBlockCount(1500)
            self.log_text.setMinimumHeight(56)
            log_font = QtGui.QFont("Consolas" if os.name == "nt" else "Monospace", 9)
            log_font.setStyleHint(QtGui.QFont.StyleHint.Monospace)
            self.log_text.setFont(log_font)
            prog_lay.addWidget(self.log_text, 1)

            # Keep extras_group at full natural height so buttons are never squished.
            self.extras_group.setMinimumHeight(self.extras_group.sizeHint().height())
            lower_lay.addWidget(self.prog_group, 1)
            lower_lay.setSpacing(6)
            self.splitter.addWidget(lower_pane)
            self.splitter.setStretchFactor(0, 3)
            self.splitter.setStretchFactor(1, 2)
            outer.addWidget(self.splitter, 1)

            # 5. Bottom action bar (pinned outside splitter — never clipped)
            bottom = QtWidgets.QHBoxLayout()
            bottom.setSpacing(8)
            self.status_lbl = QtWidgets.QLabel(self._t("status_ready"))
            self.status_lbl.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Ignored, QtWidgets.QSizePolicy.Policy.Preferred
            )
            bottom.addWidget(self.status_lbl, 1)

            self.cancel_btn = QtWidgets.QPushButton(self._t("btn_cancel"))
            self.cancel_btn.setMinimumWidth(96)
            self.cancel_btn.clicked.connect(self._on_cancel)
            bottom.addWidget(self.cancel_btn)

            self.download_btn = QtWidgets.QPushButton(self._t("btn_download"))
            self.download_btn.setMinimumWidth(104)
            self.download_btn.clicked.connect(self._on_download)
            bottom.addWidget(self.download_btn)

            self.patch_btn = QtWidgets.QPushButton(self._t("btn_patch"))
            self.patch_btn.setObjectName("primaryButton")
            self.patch_btn.setMinimumWidth(138)
            self.patch_btn.clicked.connect(self._on_patch)
            bottom.addWidget(self.patch_btn)
            outer.addLayout(bottom)

            # Wire option persistence after widgets exist.
            for chk in (self.chk_ev, self.chk_poi, self.chk_frway, self.chk_zcode, self.chk_cameras, self.chk_map_icons, self.chk_all_drivable, self.chk_use_cache):
                chk.toggled.connect(self._on_option_changed)
            self.house_combo.currentTextChanged.connect(self._on_option_changed)
            self.output_mode_combo.currentIndexChanged.connect(self._on_option_changed)
            self.cws_url_edit.editingFinished.connect(self._on_option_changed)

        def _apply_settings_to_widgets(self) -> None:
            for chk, key in (
                (self.chk_ev, "opt_ev"),
                (self.chk_poi, "opt_poi"),
                (self.chk_frway, "opt_frway"),
                (self.chk_zcode, "opt_zcode"),
                (self.chk_cameras, "opt_cameras"),
                (self.chk_map_icons, "opt_map_icons"),
                (self.chk_all_drivable, "opt_all_drivable"),
                (self.chk_use_cache, "opt_use_cache"),
            ):
                chk.blockSignals(True)
                chk.setChecked(bool(self.settings.get(key, True)))
                chk.blockSignals(False)

            self.house_combo.blockSignals(True)
            h_val = str(self.settings.get("opt_house", "cities"))
            self.house_combo.setCurrentText(h_val if h_val in ("off", "cities", "full") else "cities")
            self.house_combo.blockSignals(False)

            self.output_mode_combo.blockSignals(True)
            om_val = str(self.settings.get("opt_output_mode", "compact"))
            om_idx = self.output_mode_combo.findData(om_val if om_val in ("compact", "full") else "compact")
            self.output_mode_combo.setCurrentIndex(max(0, om_idx))
            self.output_mode_combo.blockSignals(False)

            self.cws_url_edit.blockSignals(True)
            self.cws_url_edit.setText(str(self.settings.get("cws_url", "")))
            self.cws_url_edit.blockSignals(False)

        def _apply_language(self) -> None:
            self.setWindowTitle(self._t("win_title"))
            self.subtitle_lbl.setText(self._t("subtitle", ver=APP_VERSION))
            self.about_btn.setText(self._t("btn_about"))
            self.ref_group.setTitle(_qt_amp(self._t("frame_ref")))
            self.ref_path_lbl.setText(self._t("lbl_img_path"))
            self.browse_btn.setText(_qt_amp(self._t("btn_browse")))
            self.map_group.setTitle(_qt_amp(self._t("frame_map")))
            self.sel_map_lbl.setText(self._t("lbl_select_map"))
            self.filter_edit.setPlaceholderText(self._t("filter_placeholder"))
            self.clear_sel_btn.setText(_qt_amp(self._t("btn_clear_sel")))
            self.extras_group.setTitle(_qt_amp(self._t("frame_opts")))
            self.chk_ev.setText(_qt_amp(self._t("opt_ev")))
            self.chk_poi.setText(_qt_amp(self._t("opt_poi")))
            self.chk_frway.setText(_qt_amp(self._t("opt_frway")))
            self.chk_zcode.setText(_qt_amp(self._t("opt_zcode")))
            self.chk_cameras.setText(_qt_amp(self._t("opt_cameras")))
            self.chk_map_icons.setText(_qt_amp(self._t("opt_map_icons")))
            self.lbl_buildings.setText(self._t("lbl_buildings"))
            self.lbl_buildings_hint.setText(self._t("buildings_hint"))
            self.lbl_output_mode.setText(self._t("lbl_output_mode"))
            self.output_mode_combo.setItemText(0, self._t("output_compact"))
            self.output_mode_combo.setItemText(1, self._t("output_full"))
            self.lbl_cws_url.setText(self._t("lbl_cws_url"))
            self.cws_url_edit.setPlaceholderText(self._t("cws_placeholder"))
            self.chk_all_drivable.setText(_qt_amp(self._t("opt_all_drivable")))
            self.chk_use_cache.setText(_qt_amp(self._t("opt_use_cache")))
            self.clear_cache_btn.setText(_qt_amp(self._t("btn_clear_cache")))
            self.prog_group.setTitle(_qt_amp(self._t("frame_prog")))
            self.open_out_btn.setText(_qt_amp(self._t("btn_open_out")))
            self.patch_btn.setText(_qt_amp(self._t("btn_patch")))
            self.download_btn.setText(_qt_amp(self._t("btn_download")))
            self.cancel_btn.setText(_qt_amp(self._t("btn_cancel")))
            if not self.busy:
                self.status_lbl.setText(self._t("status_ready"))
            if self.ref_info is None and not self.ref_edit.text().strip():
                self.ref_badge_lbl.setText(self._t("ref_none"))
            elif self.ref_info is not None:
                self._apply_ref_ok(self.ref_info)
            self._apply_cache_label()
            self._update_selection_summary()

        def _on_lang_change(self, text: str) -> None:
            new_lang = text.strip().lower()
            if new_lang in UI_STRINGS and new_lang != self.lang:
                self.lang = new_lang
                self._apply_language()
                self._persist_settings()

        def _on_option_changed(self, *_args) -> None:
            self._update_selection_summary()
            self._persist_settings()

        def _show_eula_dialog(self) -> None:
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle(self._t("eula_title"))
            dlg.resize(660, 480)
            dlg.setMinimumSize(480, 360)
            lay = QtWidgets.QVBoxLayout(dlg)
            lay.setContentsMargins(14, 14, 14, 14)
            lay.setSpacing(10)

            hdr = QtWidgets.QHBoxLayout()
            if not logo_pixmap.isNull():
                ic = QtWidgets.QLabel()
                ic.setPixmap(
                    logo_pixmap.scaled(36, 36, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
                hdr.addWidget(ic)
            tl = QtWidgets.QLabel(self._t("eula_title"))
            tf = QtGui.QFont(tl.font())
            tf.setPointSize(11)
            tf.setBold(True)
            tl.setFont(tf)
            hdr.addWidget(tl, 1)
            lay.addLayout(hdr)

            txt = QtWidgets.QPlainTextEdit()
            txt.setObjectName("logBox")
            txt.setReadOnly(True)
            txt.setPlainText(load_eula_text())
            lf = QtGui.QFont("Consolas" if os.name == "nt" else "Monospace", 9)
            lf.setStyleHint(QtGui.QFont.StyleHint.Monospace)
            txt.setFont(lf)
            lay.addWidget(txt, 1)

            btns = QtWidgets.QHBoxLayout()
            btns.addStretch(1)
            close_btn = QtWidgets.QPushButton(self._t("eula_close"))
            close_btn.clicked.connect(dlg.accept)
            btns.addWidget(close_btn)
            lay.addLayout(btns)
            dlg.exec()

        def _show_about_dialog(self) -> None:
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle(self._t("about_title"))
            dlg.setMinimumWidth(420)
            lay = QtWidgets.QVBoxLayout(dlg)
            lay.setContentsMargins(20, 18, 20, 16)
            lay.setSpacing(10)
            if not logo_pixmap.isNull():
                ic = QtWidgets.QLabel()
                ic.setPixmap(
                    logo_pixmap.scaled(88, 88, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
                ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lay.addWidget(ic)
            body = QtWidgets.QLabel(self._t("about_body", ver=APP_VERSION))
            body.setAlignment(Qt.AlignmentFlag.AlignCenter)
            body.setWordWrap(True)
            lay.addWidget(body)
            close_btn = QtWidgets.QPushButton(self._t("eula_close"))
            close_btn.clicked.connect(dlg.accept)
            btn_row = QtWidgets.QHBoxLayout()
            btn_row.addStretch(1)
            btn_row.addWidget(close_btn)
            btn_row.addStretch(1)
            lay.addLayout(btn_row)
            dlg.exec()

        def _append_log(self, text: str) -> None:
            is_dl_pct = bool(re.match(r"^\[\d+/\d+\] Downloading .+: \d+\.\d+%", text))
            if is_dl_pct and self._last_log_was_dl_pct:
                cursor = self.log_text.textCursor()
                cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
                cursor.movePosition(QtGui.QTextCursor.MoveOperation.StartOfBlock, QtGui.QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
                cursor.insertText(text)
            else:
                self.log_text.appendPlainText(text)
            sb = self.log_text.verticalScrollBar()
            sb.setValue(sb.maximum())
            self._last_log_was_dl_pct = is_dl_pct

        def _apply_status(self, text: str) -> None:
            self.status_lbl.setText(text)
            self.status_lbl.setToolTip(text)
            self._append_log(text)

        def _apply_progress(self, pct: float) -> None:
            clamped = max(0.0, min(100.0, float(pct)))
            self.progress_bar.setValue(int(round(clamped)))
            self.pct_lbl.setText(f"{int(round(clamped))}%")

        def _tick_elapsed(self) -> None:
            if self.busy and self._job_start_time is not None:
                self.elapsed_lbl.setText(_fmt_elapsed(time.monotonic() - self._job_start_time))

        def _apply_busy(self, busy: bool) -> None:
            self.busy = busy
            enabled = not busy
            self.browse_btn.setEnabled(enabled)
            self.download_btn.setEnabled(enabled)
            self.patch_btn.setEnabled(enabled)
            self.ref_edit.setEnabled(enabled)
            self.clear_cache_btn.setEnabled(enabled)
            self.clear_sel_btn.setEnabled(enabled)
            self.tree.setEnabled(enabled)
            if busy:
                self._job_start_time = time.monotonic()
                self.elapsed_lbl.setText("00:00")
                self._elapsed_timer.start()
            else:
                self._elapsed_timer.stop()
                if self._job_start_time is not None:
                    self.elapsed_lbl.setText(_fmt_elapsed(time.monotonic() - self._job_start_time))
                self._job_start_time = None

        def _set_status(self, text: str) -> None:
            self.bridge.status.emit(text)

        def _set_progress(self, pct: float) -> None:
            self.bridge.progress.emit(pct)

        def _set_busy(self, busy: bool) -> None:
            self.bridge.busy.emit(busy)

        def _apply_series_controls(self, series: str) -> None:
            is_qy7 = (series or "QY8").upper() == "QY7"
            self.chk_zcode.setEnabled(not is_qy7)
            self.house_combo.setEnabled(not is_qy7)
            self.output_mode_combo.setEnabled(not is_qy7)
            if is_qy7:
                full_idx = self.output_mode_combo.findData("full")
                if full_idx >= 0:
                    self.output_mode_combo.blockSignals(True)
                    self.output_mode_combo.setCurrentIndex(full_idx)
                    self.output_mode_combo.blockSignals(False)

        def _apply_ref_ok(self, info: dict) -> None:
            series = (info.get("series") or "QY8").upper()
            label = info["db_info"] or info["clarion_id"] or f"{series} SD"
            tiles = int(info.get("tile_count", 0))
            sz = _fmt_bytes(info["size_bytes"])
            self._apply_series_controls(series)
            if series == "QY7" or tiles >= 30:
                self.ref_badge_lbl.setText(self._t("ref_stock", series=series, label=label, tiles=tiles, size=sz))
                self.ref_badge_lbl.setObjectName("badgeStock")
            else:
                self.ref_badge_lbl.setText(self._t("ref_compact", series=series, label=label, tiles=tiles, size=sz))
                self.ref_badge_lbl.setObjectName("badgeCompact")
            self.ref_badge_lbl.style().unpolish(self.ref_badge_lbl)
            self.ref_badge_lbl.style().polish(self.ref_badge_lbl)
            self._update_selection_summary()

        def _apply_ref_err(self, err_s: str) -> None:
            self.ref_badge_lbl.setText(self._t("ref_invalid", err=err_s))
            self.ref_badge_lbl.setObjectName("badgeInvalid")
            self.ref_badge_lbl.style().unpolish(self.ref_badge_lbl)
            self.ref_badge_lbl.style().polish(self.ref_badge_lbl)
            self._update_selection_summary()

        def _apply_cache_label(self) -> None:
            cnt, sz = build_cache_stats(self.cache_dir)
            if cnt == 0 and sz == 0:
                self.cache_lbl.setText(self._t("cache_empty"))
            else:
                self.cache_lbl.setText(self._t("cache_info", cnt=cnt, size=_fmt_bytes(sz)))

        def _on_clear_cache(self) -> None:
            if self.busy:
                return
            cnt, sz = build_cache_stats(self.cache_dir)
            if cnt == 0 and sz == 0:
                QtWidgets.QMessageBox.information(
                    self, self._t("dlg_cache_empty_title"), self._t("dlg_cache_empty_body")
                )
                return
            ans = QtWidgets.QMessageBox.question(
                self,
                self._t("dlg_cache_clear_title"),
                self._t("dlg_cache_clear_body", cnt=cnt, size=_fmt_bytes(sz)),
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            freed = clear_build_cache(self.cache_dir)
            self._apply_cache_label()
            self._update_selection_summary()
            self._apply_status(self._t("status_cache_cleared", size=_fmt_bytes(freed)))

        def _on_open_output(self) -> None:
            if self.last_output_path is not None:
                try:
                    reveal_in_file_manager(self.last_output_path)
                except Exception as exc:
                    QtWidgets.QMessageBox.critical(self, self._t("dlg_open_log_err"), str(exc))

        def _current_extras(self) -> ExtrasOptions:
            return ExtrasOptions(
                ev=bool(self.chk_ev.isChecked()),
                poi=bool(self.chk_poi.isChecked()),
                frway=bool(self.chk_frway.isChecked()),
                zcode=bool(self.chk_zcode.isChecked()),
                cameras=bool(self.chk_cameras.isChecked()),
                map_icons=bool(self.chk_map_icons.isChecked()),
                house_mode=str(self.house_combo.currentText() or "cities"),
                output_mode=str(self.output_mode_combo.currentData() or "compact"),
                cws_url=self.cws_url_edit.text().strip(),
                all_drivable=bool(self.chk_all_drivable.isChecked()),
                use_build_cache=bool(self.chk_use_cache.isChecked()),
            )

        def _update_selection_summary(self) -> None:
            targets = self.selection.minimal_pbf_targets()
            if not targets:
                self.sel_summary_lbl.setText(self._t("sel_none"))
                self.cache_hit_lbl.setVisible(False)
                return
            cached_paths: list[Path] = []
            cached = 0
            for n in targets:
                p = pbf_cache_path(self.cache_dir, n)
                if p.is_file() and p.stat().st_size > 0:
                    cached += 1
                    cached_paths.append(p)
            missing = len(targets) - cached
            names = ", ".join(n.name for n in targets[:4])
            if len(targets) > 4:
                names += f" (+{len(targets) - 4})"
            self.sel_summary_lbl.setText(
                self._t("sel_summary", names=names, cached=cached, missing=missing)
            )
            hit_txt = ""
            if missing == 0 and self.ref_info is not None and self.chk_use_cache.isChecked():
                if not self._installed_backend_probed:
                    self._installed_backend_probed = True
                    try:
                        self._installed_backend_cache = detect_osm2clarion_backend()
                    except Exception:
                        self._installed_backend_cache = None
                ck = compute_build_cache_key(
                    self.ref_info,
                    targets,
                    cached_paths,
                    self._current_extras(),
                    backend=self._installed_backend_cache,
                )
                if ck is not None and load_build_cache(self.cache_dir, ck) is not None:
                    hit_txt = self._t("cache_hit_badge")
            if hit_txt:
                self.cache_hit_lbl.setText(hit_txt)
                self.cache_hit_lbl.setVisible(True)
            else:
                self.cache_hit_lbl.setVisible(False)

        def _on_filter_change(self, _text: str) -> None:
            self._populate_tree()

        def _on_clear_selection(self) -> None:
            if self.busy:
                return
            self.selection._checked_leaves.clear()
            self._sync_tree_check_states()
            self._update_selection_summary()

        def _toggle_dropdown(self) -> None:
            self.dropdown_open = not self.dropdown_open
            self.tree.setVisible(self.dropdown_open)
            self.toggle_btn.setText("▲" if self.dropdown_open else "▼")

        @staticmethod
        def _qt_check_state(state_str: str) -> Qt.CheckState:
            if state_str == "checked":
                return Qt.CheckState.Checked
            if state_str == "partial":
                return Qt.CheckState.PartiallyChecked
            return Qt.CheckState.Unchecked

        def _populate_tree(self) -> None:
            open_ids = {nid for nid, it in self._tree_items.items() if it.isExpanded()}
            self._populating_tree = True
            self.tree.blockSignals(True)
            try:
                self.tree.clear()
                self._tree_items.clear()
                query = self.filter_edit.text()
                visible = self.selection.filter_visible(query)
                auto_expand = bool(_normalize_text(query))

                def insert(parent_widget, nid: str) -> None:
                    if nid not in visible:
                        return
                    node = self.catalog.nodes[nid]
                    item = QtWidgets.QTreeWidgetItem(parent_widget, [node.name])
                    item.setData(0, Qt.ItemDataRole.UserRole, nid)
                    item.setFlags(
                        item.flags()
                        | Qt.ItemFlag.ItemIsUserCheckable
                        | Qt.ItemFlag.ItemIsEnabled
                        | Qt.ItemFlag.ItemIsSelectable
                    )
                    item.setCheckState(0, self._qt_check_state(self.selection.node_state(nid)))
                    item.setExpanded(auto_expand or (nid in open_ids))
                    self._tree_items[nid] = item
                    for cid in node.children:
                        insert(item, cid)

                for rid in self.catalog.roots:
                    insert(self.tree, rid)
            finally:
                self.tree.blockSignals(False)
                self._populating_tree = False

        def _sync_tree_check_states(self) -> None:
            self._populating_tree = True
            self.tree.blockSignals(True)
            try:
                for nid, item in self._tree_items.items():
                    if nid in self.catalog.nodes:
                        item.setCheckState(0, self._qt_check_state(self.selection.node_state(nid)))
            finally:
                self.tree.blockSignals(False)
                self._populating_tree = False

        def _on_tree_item_changed(self, item: QtWidgets.QTreeWidgetItem, col: int) -> None:
            if self._populating_tree or col != 0:
                return
            nid = item.data(0, Qt.ItemDataRole.UserRole)
            if not nid or nid not in self.catalog.nodes:
                return
            self.selection.toggle(nid)
            self._sync_tree_check_states()
            self._update_selection_summary()

        def _apply_catalog(self, cat: object) -> None:
            prev_checked = self.selection._checked_leaves.intersection(cat.nodes.keys())
            self.catalog = cat
            self.selection = SelectionState(cat)
            self.selection._checked_leaves.update(prev_checked)
            self._populate_tree()
            self._update_selection_summary()

        def _start_catalog_refresh(self) -> None:
            def worker() -> None:
                cat = load_or_fetch_catalog(self.cache_dir, allow_network=True)
                self.bridge.catalog_ready.emit(cat)

            threading.Thread(target=worker, daemon=True).start()

        def _inspect_ref_async(self, ref_path: Path) -> None:
            self.ref_badge_lbl.setText(self._t("ref_inspecting"))
            self.ref_badge_lbl.setObjectName("hintLabel")
            self.ref_badge_lbl.style().unpolish(self.ref_badge_lbl)
            self.ref_badge_lbl.style().polish(self.ref_badge_lbl)
            self._apply_status(self._t("ref_inspecting"))

            def worker() -> None:
                try:
                    info = inspect_reference_image(ref_path)
                    self.ref_info = info
                    label = info["db_info"] or info["clarion_id"] or "QY8 SD"
                    self.bridge.ref_ok.emit(info)
                    self._set_status(
                        self._t("status_ready_ref", label=label, size=_fmt_bytes(info["size_bytes"]))
                    )
                except Exception as exc:
                    self.ref_info = None
                    err_s = str(exc)
                    self.bridge.ref_err.emit(err_s)
                    self._set_status(self._t("ref_invalid", err=err_s))

            threading.Thread(target=worker, daemon=True).start()

        def _on_ref_edit_finished(self) -> None:
            if self.busy:
                return
            txt = self.ref_edit.text().strip()
            if not txt:
                self.ref_info = None
                self.ref_badge_lbl.setText(self._t("ref_none"))
                self.ref_badge_lbl.setObjectName("hintLabel")
                self.ref_badge_lbl.style().unpolish(self.ref_badge_lbl)
                self.ref_badge_lbl.style().polish(self.ref_badge_lbl)
                self._update_selection_summary()
                return
            p = Path(txt)
            if p.is_file() and (self.ref_info is None or self.settings.get("last_ref_img") != txt):
                self._persist_settings()
                self._inspect_ref_async(p)

        def _on_browse(self) -> None:
            initial_dir = ""
            cur = self.ref_edit.text().strip()
            if cur and Path(cur).parent.is_dir():
                initial_dir = str(Path(cur).parent)
            picked, _ = QtWidgets.QFileDialog.getOpenFileName(
                self,
                self._t("frame_ref"),
                initial_dir,
                "Disk images (*.img *.IMG);;All files (*.*)",
            )
            if not picked:
                return
            self.ref_edit.setText(picked)
            self._persist_settings()
            self._inspect_ref_async(Path(picked))

        def _on_download(self) -> None:
            if self.busy:
                return
            targets = self.selection.minimal_pbf_targets()
            if not targets:
                QtWidgets.QMessageBox.information(
                    self, self._t("dlg_no_map_title"), self._t("dlg_no_map_body")
                )
                return
            self.cancel_event.clear()
            self._apply_progress(0.0)
            self._apply_busy(True)

            def worker() -> None:
                try:
                    download_pbfs(
                        targets,
                        self.cache_dir,
                        self._set_status,
                        self.cancel_event,
                        on_percent=self._set_progress,
                    )
                    self._set_progress(100.0)
                    self._set_status(self._t("status_dl_done", cnt=len(targets)))
                except CancelledError:
                    self._set_status(self._t("status_dl_cancel"))
                except Exception as exc:
                    self._set_status(self._t("status_dl_err", err=exc))
                finally:
                    self.bridge.update_summary.emit()
                    self._set_busy(False)

            threading.Thread(target=worker, daemon=True).start()

        def _apply_patch_done(self, path_s: str, size_s: str, elapsed_s: str) -> None:
            self.open_out_btn.setEnabled(True)
            ans = QtWidgets.QMessageBox.question(
                self,
                self._t("dlg_done_title"),
                self._t("dlg_done_body", path=path_s, size=size_s, elapsed=elapsed_s),
            )
            if ans == QtWidgets.QMessageBox.StandardButton.Yes:
                self._on_open_output()

        def _on_patch(self) -> None:
            if self.busy:
                return
            ref_str = self.ref_edit.text().strip()
            if not ref_str:
                QtWidgets.QMessageBox.information(
                    self, self._t("dlg_no_ref_title"), self._t("dlg_no_ref_body")
                )
                return
            ref_img = Path(ref_str)
            targets = self.selection.minimal_pbf_targets()
            if not targets:
                QtWidgets.QMessageBox.information(
                    self, self._t("dlg_no_map_title"), self._t("dlg_no_map_body")
                )
                return

            try:
                cov = check_reference_coverage(ref_img, targets)
            except Exception as exc:
                QtWidgets.QMessageBox.critical(self, self._t("dlg_ref_err_title"), str(exc))
                return
            if cov["missing_search"] or cov["missing_tiles"] or cov["unsupported"]:
                QtWidgets.QMessageBox.critical(
                    self, self._t("dlg_missing_data_title"), format_coverage_error(cov)
                )
                return

            if self.ref_info and 0 < self.ref_info.get("tile_count", 0) < 30:
                ans = QtWidgets.QMessageBox.question(
                    self,
                    self._t("dlg_compact_title"),
                    self._t("dlg_compact_body", tiles=self.ref_info["tile_count"]),
                )
                if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                    return

            subregions = [n for n in targets if n.parent_id is not None]
            if subregions:
                summary = "\n".join(f"  • {n.name} ({n.iso2 or '?'})" for n in subregions[:8])
                if len(subregions) > 8:
                    summary += f"\n  • ... (+{len(subregions) - 8})"
                ans = QtWidgets.QMessageBox.question(
                    self,
                    self._t("dlg_sub_title"),
                    self._t("dlg_sub_body", summary=summary),
                )
                if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                    return

            missing = [
                n
                for n in targets
                if not (
                    pbf_cache_path(self.cache_dir, n).is_file()
                    and pbf_cache_path(self.cache_dir, n).stat().st_size > 0
                )
            ]
            if missing:
                names = ", ".join(n.name for n in missing[:5])
                if len(missing) > 5:
                    names += f", ... (+{len(missing) - 5})"
                ans = QtWidgets.QMessageBox.question(
                    self,
                    self._t("dlg_dl_title"),
                    self._t("dlg_dl_body", cnt=len(missing), names=names),
                )
                if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                    return

            init_out_dir = self.settings.get("last_out_dir") or str(ref_img.parent)
            if not Path(init_out_dir).is_dir():
                init_out_dir = str(ref_img.parent)
            cur_series = (self.ref_info or {}).get("series", "QY8")
            default_out = str(Path(init_out_dir) / suggest_output_filename(targets, series=cur_series))
            out_str, _ = QtWidgets.QFileDialog.getSaveFileName(
                self,
                self._t("dlg_save_title"),
                default_out,
                "Disk images (*.img);;All files (*.*)",
            )
            if not out_str:
                return
            out_img = Path(out_str)
            if out_img.suffix.lower() != ".img":
                out_img = out_img.with_suffix(".img")
            try:
                validate_output_path(ref_img, out_img)
            except ValueError as exc:
                QtWidgets.QMessageBox.critical(self, self._t("dlg_bad_out_title"), str(exc))
                return

            try:
                space_ok, out_free, tmp_free = check_free_space(out_img.parent)
                if not space_ok:
                    ans = QtWidgets.QMessageBox.question(
                        self,
                        self._t("dlg_space_title"),
                        self._t(
                            "dlg_space_body",
                            need=MIN_FREE_GB,
                            out_free=_fmt_bytes(out_free),
                            tmp_free=_fmt_bytes(tmp_free),
                        ),
                    )
                    if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                        return
            except OSError:
                pass

            self.settings["last_out_dir"] = str(out_img.parent)
            self._persist_settings()
            extras = self._current_extras()
            self.cancel_event.clear()
            self._apply_progress(0.0)
            self._apply_busy(True)

            def worker() -> None:
                started = time.monotonic()
                try:
                    pbf_paths = download_pbfs(
                        targets,
                        self.cache_dir,
                        self._set_status,
                        self.cancel_event,
                        on_percent=self._set_progress,
                    )
                    self._set_progress(0.0)
                    pack_res = run_patch_pipeline(
                        ref_img,
                        out_img,
                        targets,
                        pbf_paths,
                        self._set_status,
                        self.cancel_event,
                        self.proc_holder,
                        extras=extras,
                        on_percent=self._set_progress,
                        cache_dir=self.cache_dir,
                    )
                    self._set_progress(100.0)
                    self.last_output_path = out_img
                    elapsed_s = _fmt_elapsed(time.monotonic() - started)
                    self.bridge.patch_done.emit(
                        str(out_img), _fmt_bytes(pack_res["output_bytes"]), elapsed_s
                    )
                except CancelledError:
                    self._set_status(self._t("status_patch_cancel"))
                except Exception as exc:
                    self._set_status(self._t("status_patch_err", err=exc))
                finally:
                    self.bridge.refresh_cache.emit()
                    self.bridge.update_summary.emit()
                    self._set_busy(False)

            threading.Thread(target=worker, daemon=True).start()

        def _on_cancel(self) -> None:
            if self.busy:
                self.cancel_event.set()
                if self.proc_holder:
                    try:
                        self.proc_holder[0].terminate()
                    except Exception:
                        pass
                self._apply_status(self._t("status_cancelling"))
            else:
                self.close()

        def closeEvent(self, event: QtGui.QCloseEvent) -> None:
            self._persist_settings()
            self.cancel_event.set()
            if self.proc_holder:
                try:
                    self.proc_holder[0].terminate()
                except Exception:
                    pass
            super().closeEvent(event)

    win = MapBuilderWindow()
    win.show()
    return app.exec()


# ---------------------------------------------------------------------------
# Headless selftest (no Tk window, no external network)
# ---------------------------------------------------------------------------

def run_selftest() -> int:
    passed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"FAIL {name}: {detail}")
        passed += 1

    # 1. parse_geofabrik_index: lifts countries to roots and propagates iso2.
    sample_index = {
        "type": "FeatureCollection",
        "features": [
            {"properties": {"id": "europe", "name": "Europe", "urls": {"pbf": "http://x/eu.pbf"}}},
            {"properties": {"id": "south-america", "name": "South America", "urls": {"pbf": "http://x/sa.pbf"}}},
            {"properties": {"id": "portugal", "parent": "europe", "name": "Portugal", "iso3166-1:alpha2": ["PT"], "urls": {"pbf": "http://x/pt.pbf"}}},
            {"properties": {"id": "spain", "parent": "europe", "name": "Spain", "iso3166-1:alpha2": ["ES"], "urls": {"pbf": "http://x/es.pbf"}}},
            {"properties": {"id": "brazil", "parent": "south-america", "name": "Brazil", "iso3166-1:alpha2": ["BR"], "urls": {"pbf": "http://x/br.pbf"}}},
            {"properties": {"id": "sudeste", "parent": "brazil", "name": "Sudeste", "urls": {"pbf": "http://x/se.pbf"}}},
            {"properties": {"id": "sao-paulo", "parent": "sudeste", "name": "São Paulo", "urls": {"pbf": "http://x/sp.pbf"}}},
            {"properties": {"id": "minas-gerais", "parent": "sudeste", "name": "Minas Gerais", "urls": {"pbf": "http://x/mg.pbf"}}},
        ],
    }
    cat = parse_geofabrik_index(sample_index, supported_only=False)
    check(
        "parse_roots_lifted",
        cat.roots == ["brazil", "portugal", "spain"],
        str(cat.roots),
    )
    check(
        "parse_iso2_inherited",
        cat.nodes["sao-paulo"].iso2 == "BR" and cat.nodes["sudeste"].iso2 == "BR",
        str(cat.nodes["sao-paulo"].iso2),
    )

    # 2. SelectionState tri-state toggle (unchecked -> partial -> checked -> unchecked).
    sel = SelectionState(cat)
    check("sel_initial_unchecked", sel.node_state("brazil") == "unchecked")
    sel.toggle("sao-paulo")
    check(
        "sel_partial_parent",
        sel.node_state("sao-paulo") == "checked"
        and sel.node_state("sudeste") == "partial"
        and sel.node_state("brazil") == "partial",
    )
    sel.toggle("minas-gerais")
    check(
        "sel_full_parent",
        sel.node_state("sudeste") == "checked" and sel.node_state("brazil") == "checked",
    )
    sel.toggle("brazil")
    check("sel_uncheck_all", sel.node_state("sao-paulo") == "unchecked")

    # 3. minimal_pbf_targets collapses fully-checked parent with PBF URL.
    sel.toggle("brazil")
    sel.toggle("portugal")
    targets = [n.id for n in sel.minimal_pbf_targets()]
    check("minimal_targets_collapsed", targets == ["brazil", "portugal"], str(targets))
    sel.toggle("minas-gerais")
    targets_partial = [n.id for n in sel.minimal_pbf_targets()]
    check(
        "minimal_targets_partial",
        targets_partial == ["sao-paulo", "portugal"],
        str(targets_partial),
    )
    check("selected_country_codes", sel.selected_country_codes() == ["BR", "PT"])

    # 4. Accent-insensitive filtering includes ancestors and descendants.
    vis = sel.filter_visible("sao paulo")
    check("filter_accent_insensitive", vis == {"brazil", "sudeste", "sao-paulo"}, str(vis))

    # 5. win_to_wsl_path conversion & bundled backend priority.
    check(
        "win_to_wsl_drive",
        win_to_wsl_path(Path(r"C:\Users\demo\map.img")) == "/mnt/c/Users/demo/map.img",
    )
    app_dir = Path(r"C:\Program Files\OSM2Leaf")
    pairs = _candidate_native_backends(app_dir, is_frozen=True)
    check(
        "bundled_backend_first",
        pairs[0][0] == app_dir / "osm2clarion"
        and pairs[0][1][0] == app_dir / "python" / "python.exe"
        and Path(sys.executable) not in pairs[0][1],
        str(pairs[0]),
    )

    # 6. validate_output_path refuses overwriting reference image.
    with tempfile.TemporaryDirectory() as td:
        a = Path(td) / "a.img"
        b = Path(td) / "b.img"
        try:
            validate_output_path(a, a)
        except ValueError:
            passed += 1
        else:
            raise AssertionError("FAIL validate_output_same")
        validate_output_path(a, b)
        passed += 1

    # 7. download_pbfs via loopback HTTP server (streams, caches, cleans .part on cancel).
    payload = b"OSM-PBF-SYNTHETIC-" * 1024

    class _Handler(http.server.BaseHTTPRequestHandler):
        hits = 0

        def do_GET(self) -> None:
            _Handler.hits += 1
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, _fmt: str, *_args) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td)
            node = RegionNode("europe/portugal", "Portugal", None, f"http://127.0.0.1:{port}/pt.pbf", "PT")
            msgs: list[str] = []
            cancel = threading.Event()
            paths = download_pbfs([node], cdir, msgs.append, cancel)
            check("download_stream_ok", paths[0].read_bytes() == payload and _Handler.hits == 1)
            paths2 = download_pbfs([node], cdir, msgs.append, cancel)
            check("download_cache_skip", paths2 == paths and _Handler.hits == 1)
            node2 = RegionNode("europe/spain", "Spain", None, f"http://127.0.0.1:{port}/es.pbf", "ES")
            cancel.set()
            try:
                download_pbfs([node2], cdir, msgs.append, cancel)
            except CancelledError:
                part = pbf_cache_path(cdir, node2).with_name(pbf_cache_path(cdir, node2).name + ".part")
                check("download_cancel_clean", not part.exists())
            else:
                raise AssertionError("FAIL download_cancel_clean: did not raise")
    finally:
        server.shutdown()
        server.server_close()

    # 8. inspect_reference_image on a synthetic 2-partition QY8 image.
    with tempfile.TemporaryDirectory() as td:
        img = Path(td) / "ref.img"
        p0_lba = 64
        geom = qy8_map_pack._choose_fat32_geometry(1024 * 1024, 256 * 1024, min_clusters=16, align_sectors=8)
        with img.open("wb") as fh:
            pre = bytearray(p0_lba * qy8_sd.SECTOR)
            pre[0x1FE:0x200] = b"\x55\xaa"
            import struct

            struct.pack_into("<B3xB3xII", pre, 446, 0, 0x0C, p0_lba, geom["total_sectors"])
            struct.pack_into("<B3xB3xII", pre, 446 + 16, 0, 0x0C, p0_lba + geom["total_sectors"], 16)
            pre[0x200:0x20A] = b"CLARION ID"
            pre[0x200 + 446 : 0x200 + 512] = pre[446:512]
            fh.write(pre)
            b = qy8_map_pack.Fat32Builder(fh, p0_lba, geom)
            dv = b.mkdir(b.root_clus, "VER_INFO")
            b.add_file_bytes(dv, "DB_INFO.TXT", b"GEURX-30-106-100 | 0100 | 18-04\n")
            b.finalize()
            fh.seek((p0_lba + geom["total_sectors"] + 16) * qy8_sd.SECTOR - 1)
            fh.write(b"\x00")
        info = inspect_reference_image(img)
        check(
            "inspect_ref_image",
            info["clarion_id"] == "CLARION ID"
            and info["db_info"] == "GEURX-30-106-100"
            and info["partition_count"] == 2
            and info["lba1_synced"] is True,
            str(info),
        )

    # 9. ExtrasOptions validation, defaults, time estimates, and Rust backend detection.
    opts = ExtrasOptions()
    opts.validate()
    check("extras_defaults", opts.ev and opts.poi and opts.frway and opts.zcode and opts.house_mode == "cities")
    check("extras_estimate_rust_faster", opts.estimated_minutes(True) < opts.estimated_minutes(False))
    try:
        ExtrasOptions(house_mode="invalid").validate()
    except ValueError:
        passed += 1
    else:
        raise AssertionError("FAIL extras_invalid_house_mode")
    with tempfile.TemporaryDirectory() as td:
        fake_exe = Path(td) / "qy8-extras.exe"
        fake_exe.write_bytes(b"MZ")
        eb = detect_extras_backend(Path(td), is_frozen=True)
        check("extras_detect_rust", eb["mode"] == "rust" and Path(eb["exe"]) == fake_exe, str(eb))

    # 10. extract_stock_extras_from_image on synthetic QY8 FAT32 image.
    with tempfile.TemporaryDirectory() as td:
        import struct
        import zlib

        img = Path(td) / "stock.img"
        dst = Path(td) / "extracted"
        p0_lba = 64
        geom = qy8_map_pack._choose_fat32_geometry(1024 * 1024, 256 * 1024, min_clusters=16, align_sectors=8)
        pt_plain = b"SYNTH-POINT027-" * 32
        pt_cmp = zlib.compress(pt_plain)
        pt_ind = struct.pack("<IIIII", len(pt_plain), len(pt_cmp), 1, 0x10000, 0)
        with img.open("wb") as fh:
            pre = bytearray(p0_lba * qy8_sd.SECTOR)
            pre[0x1FE:0x200] = b"\x55\xaa"
            struct.pack_into("<B3xB3xII", pre, 446, 0, 0x0C, p0_lba, geom["total_sectors"])
            fh.write(pre)
            b = qy8_map_pack.Fat32Builder(fh, p0_lba, geom)
            r1 = b.mkdir(b.root_clus, "REFER001")
            r2 = b.mkdir(b.root_clus, "REFER002")
            mp = b.mkdir(b.root_clus, "MAPAL001")
            b.add_file_bytes(r2, "POINT027.DAT", b"EV")
            b.add_file_bytes(r2, "COORD001.DAT", b"CO")
            b.add_file_bytes(r1, "POINT027.DAT.cmp", pt_cmp)
            b.add_file_bytes(r1, "POINT027.DAT.ind", pt_ind)
            b.add_file_bytes(mp, "B38R070R.DAT", b"T" * 0x1000)
            b.finalize()
        ext = extract_stock_extras_from_image(img, 27, dst)
        check(
            "extract_stock_extras",
            "ev_stock.DAT" in ext
            and "coord_stock.DAT" in ext
            and "point_stock.DAT" in ext
            and (dst / "point_stock.DAT").read_bytes() == pt_plain
            and "template.DAT" in ext
            and (dst / "template.DAT").stat().st_size == 0x1000,
            str(ext),
        )

    # 11. Geofabrik ISO2 fallback (azores, great-britain, kosovo iso3166-2) & HTML cleanup.
    fb_index = {
        "features": [
            {"properties": {"id": "europe", "name": "Europe"}},
            {"properties": {"id": "azores", "parent": "europe", "name": "Azores", "urls": {"pbf": "http://x/az.pbf"}}},
            {"properties": {"id": "great-britain", "parent": "europe", "name": "Great Britain", "urls": {"pbf": "http://x/gb.pbf"}}},
            {"properties": {"id": "kosovo", "parent": "europe", "name": "Kosovo", "iso3166-2": ["RS-KM"], "urls": {"pbf": "http://x/xk.pbf"}}},
            {"properties": {"id": "dolnoslaskie", "parent": "europe", "name": "Dolnośląskie<br />(Lower Silesian)", "urls": {"pbf": "http://x/pl.pbf"}}},
        ]
    }
    fb_cat = parse_geofabrik_index(fb_index, supported_only=False)
    check(
        "iso2_fallbacks",
        fb_cat.nodes["azores"].iso2 == "PT"
        and fb_cat.nodes["great-britain"].iso2 == "GB"
        and fb_cat.nodes["kosovo"].iso2 == "RS",
        str({k: fb_cat.nodes[k].iso2 for k in ("azores", "great-britain", "kosovo")}),
    )
    check(
        "html_name_cleanup",
        fb_cat.nodes["dolnoslaskie"].name == "Dolnośląskie (Lower Silesian)",
        fb_cat.nodes["dolnoslaskie"].name,
    )

    # 12. _discover_o2c_extras_inputs discovers tiles, shapes, and boundary WKB.
    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        (wd / "MAPAL001").mkdir()
        (wd / "icons").mkdir()
        t_path = wd / "MAPAL001" / "B38R070R.DAT"
        s_path = wd / "B38R070R.shapes.json"
        b_path = wd / "icons" / "boundary.wkb"
        t_path.write_bytes(b"T")
        s_path.write_text("[]", encoding="utf-8")
        b_path.write_bytes(b"B")
        tf, sf, bf = _discover_o2c_extras_inputs(wd)
        check("discover_extras_inputs", tf == [t_path] and sf == [s_path] and bf == b_path, str((tf, sf, bf)))

    # 13. extract_allow_neighbour_arg, _inject_allow_failures, _find_generated_profile.
    nbr = extract_allow_neighbour_arg([
        "Spain's cells overlap the areas of Africa, Andalucía.",
        "run again with --allow-neighbour africa,andalucia,europe",
    ])
    check("extract_allow_neighbour", nbr == "africa,andalucia,europe", str(nbr))
    check("extract_allow_neighbour_none", extract_allow_neighbour_arg(["no match here"]) is None)
    with tempfile.TemporaryDirectory() as td:
        ld = Path(td)
        sp_prof = ld / "spain.profile.toml"
        sp_prof.write_text('name = "spain"\n\n[build]\nmode = "area"\n', encoding="utf-8")
        check("find_generated_profile_slug", _find_generated_profile(ld, "ES") == sp_prof)
        _inject_allow_failures(sp_prof)
        once = sp_prof.read_text(encoding="utf-8")
        check("inject_allow_failures_added", "check_allow_failures" in once, once)
        _inject_allow_failures(sp_prof)
        check("inject_allow_failures_idempotent", sp_prof.read_text(encoding="utf-8") == once)

    # 14. estimate_pipeline_progress & _win_no_window_kwargs.
    p_strip = estimate_pipeline_progress("===== strip", 1, 1, True)
    p_addr = estimate_pipeline_progress("===== addr", 1, 1, True)
    p_poi = estimate_pipeline_progress("POI BUILD OK: names=1", 1, 1, True)
    p_done = estimate_pipeline_progress("Done — wrote out.img (4.7 GiB)", 1, 1, True)
    check(
        "estimate_progress_monotonic",
        p_strip is not None and p_addr is not None and p_poi is not None and p_done == 100.0
        and p_strip < p_addr < p_poi < p_done,
        str((p_strip, p_addr, p_poi, p_done)),
    )
    nw = _win_no_window_kwargs()
    check("win_no_window_type", isinstance(nw, dict) and (os.name != "nt" or "creationflags" in nw), str(nw))

    # 15. Fleet build cache: key determinism, invalidation, save/load, and Car #2 repack!
    with tempfile.TemporaryDirectory() as td:
        import struct

        td_p = Path(td)
        cdir = td_p / "cache"
        pbf_a = td_p / "pt.pbf"
        pbf_a.write_bytes(b"PBF-V1")
        node_pt = RegionNode("europe/portugal", "Portugal", None, "http://x/pt.pbf", "PT")
        ref_2018 = {"db_info": "GEURX-30-106-100"}
        ref_2017 = {"db_info": "GEURX-30-105-100"}
        k1 = compute_build_cache_key(ref_2018, [node_pt], [pbf_a], ExtrasOptions())
        k2 = compute_build_cache_key(ref_2018, [node_pt], [pbf_a], ExtrasOptions())
        k_2017 = compute_build_cache_key(ref_2017, [node_pt], [pbf_a], ExtrasOptions())
        k_strict = compute_build_cache_key(ref_2018, [node_pt], [pbf_a], ExtrasOptions(all_drivable=False))
        k_no_db = compute_build_cache_key({"db_info": ""}, [node_pt], [pbf_a], ExtrasOptions())
        check("fleet_cache_key_stable", k1 is not None and k1 == k2 and k1.startswith("PT_GEURX-30-106-100_"), str(k1))
        check("fleet_cache_key_invalidates", k1 != k_2017 and k1 != k_strict and k_no_db is None)

        # Build a synthetic compiled Car #1 image, save to fleet cache, then repack Car #2 via cache hit!
        def _make_synth_card(path: Path, tile_payload: bytes, p1_tag: bytes) -> None:
            p0_lba = 64
            geom = qy8_map_pack._choose_fat32_geometry(2 * 1024 * 1024, 256 * 1024, min_clusters=16, align_sectors=8)
            hdr = bytearray(0x400)
            hdr[0xE0 : 0xE0 + 42] = "DATA VERSION 18/02/05/01".encode("utf-16-be")[:42]
            struct.pack_into(">H", hdr, qy8_map_pack.MMAIN_LEVEL_OFF, 1)
            hdr[qy8_map_pack.MMAIN_LEVEL_OFF + 2 : qy8_map_pack.MMAIN_LEVEL_OFF + 8] = bytes([1, 1, 0, 1, 0, 1])
            with path.open("wb") as fh:
                pre = bytearray(p0_lba * qy8_sd.SECTOR)
                pre[0x1FE:0x200] = b"\x55\xaa"
                struct.pack_into("<B3xB3xII", pre, 446, 0, 0x0C, p0_lba, geom["total_sectors"])
                struct.pack_into("<B3xB3xII", pre, 446 + 16, 0, 0x0C, p0_lba + geom["total_sectors"], 16)
                pre[0x200:0x20A] = b"CLARION ID"
                pre[0x200 + 446 : 0x200 + 512] = pre[446:512]
                fh.write(pre)
                b = qy8_map_pack.Fat32Builder(fh, p0_lba, geom)
                mp = b.mkdir(b.root_clus, "MAPAL001")
                r1 = b.mkdir(b.root_clus, "REFER001")
                r2 = b.mkdir(b.root_clus, "REFER002")
                hs = b.mkdir(b.root_clus, "HOUSE001")
                dv = b.mkdir(b.root_clus, "VER_INFO")
                b.add_file_bytes(mp, "B38R070R.DAT", bytes(hdr) + tile_payload)
                b.add_file_bytes(mp, "LEV3456R.DAT", bytes(hdr) + tile_payload)
                b.add_file_bytes(r1, "ICODE001.DAT", b"ICODE")
                b.add_file_bytes(r1, "ADDRE027.DAT.cmp", b"ADDR_" + tile_payload)
                b.add_file_bytes(r1, "ADDRE027.DAT.ind", struct.pack("<IIII", len(tile_payload) + 5, len(tile_payload) + 5, 1, 0))
                b.add_file_bytes(r2, "POINT027.DAT", b"EV_STOCK")
                b.add_file_bytes(hs, "B3E706D4.DAT", b"H_STOCK")
                b.add_file_bytes(dv, "DB_INFO.TXT", b"GEURX-30-106-100 | 0100 | 18-04\n")
                b.add_file_bytes(b.root_clus, "MMAIN001.DAT", bytes(hdr))
                b.finalize()
                p1_blk = bytearray(16 * qy8_sd.SECTOR)
                p1_blk[0 : len(p1_tag)] = p1_tag
                fh.seek((p0_lba + geom["total_sectors"]) * qy8_sd.SECTOR)
                fh.write(p1_blk)

        car1_built = td_p / "car1_built.img"
        car2_ref = td_p / "car2_ref.img"
        car2_out = td_p / "car2_out.img"
        _make_synth_card(car1_built, b"COMPILED_2026_OSM", b"CAR1_P1")
        _make_synth_card(car2_ref, b"OLD_2018_STOCK", b"CAR2_UNIQUE_P1")

        extras_ov = td_p / "extras_ov"
        (extras_ov / "REFER002").mkdir(parents=True)
        (extras_ov / "HOUSE001").mkdir(parents=True)
        (extras_ov / "REFER002" / "POINT027.DAT").write_bytes(b"EV_2026_RUST")
        (extras_ov / "HOUSE001" / "B3E706D4.DAT").write_bytes(b"HOUSE_2026_RUST")

        pt_specs = qy8_map_pack.parse_country_codes("PT")
        assert k1 is not None
        save_build_cache(cdir, k1, car1_built, pt_specs, extras_ov, {"countries": ["PT"]})
        loaded = load_build_cache(cdir, k1)
        check("fleet_cache_saved_and_loaded", loaded is not None and (loaded / "MAPAL001" / "B38R070R.DAT").is_file())
        cnt, sz = build_cache_stats(cdir)
        check("fleet_cache_stats", cnt == 1 and sz > 0, str((cnt, sz)))

        # Repack Car #2 directly from Car #2's reference + cached overlay (no osm2clarion!).
        qy8_map_pack.pack_image(
            car2_ref, car2_out, pt_specs, set(), overlay_dir=loaded, min_clusters=16, align_sectors=8
        )
        with qy8_sd.Fat32Image(car2_out) as sd2:
            b38_bytes = sd2.read_file("MAPAL001/B38R070R.DAT") or b""
            ev_bytes = sd2.read_file("REFER002/POINT027.DAT") or b""
            hs_bytes = sd2.read_file("HOUSE001/B3E706D4.DAT") or b""
            sd2.fh.seek(sd2.partitions[1]["byte_offset"])
            p1_head = sd2.fh.read(14)
        check(
            "fleet_cache_car2_repack_exact",
            b38_bytes.endswith(b"COMPILED_2026_OSM")
            and ev_bytes == b"EV_2026_RUST"
            and hs_bytes == b"HOUSE_2026_RUST"
            and p1_head == b"CAR2_UNIQUE_P1",
            str((b38_bytes[-20:], ev_bytes, hs_bytes, p1_head)),
        )
        freed = clear_build_cache(cdir)
        check("fleet_cache_clear", freed > 0 and build_cache_stats(cdir) == (0, 0))

    # 16. Bundled island profiles, extra bboxes, and per-country FRWAY refs.
    if resource_path("profiles", "azores-qy8.toml").is_file() or resource_path("docs", "maps", "azores-qy8.toml").is_file():
        check("bundled_profile_azores", bundled_profile_for("azores") is not None and bundled_profile_for("europe/azores") is not None)
        check("bundled_profile_madeira", bundled_profile_for("madeira") is not None)
        check("bundled_profile_canary", bundled_profile_for("canary-islands") is not None)
    else:
        check(
            "bundled_profile_map_entries",
            _BUNDLED_PROFILES.get("azores") == "azores-qy8.toml"
            and _BUNDLED_PROFILES.get("madeira") == "madeira-qy8.toml"
            and _BUNDLED_PROFILES.get("canary-islands") == "canary-islands-qy8.toml"
            and bundled_profile_for("azores") is None,
        )
    az_n = RegionNode("europe/azores", "Azores", None, "http://x/az.pbf", "PT")
    check("extra_bboxes_azores", extra_bboxes_for([az_n]) == [(36.8, 39.9, -31.6, -24.8)])
    check("frway_refs_countries", frway_refs_for("PT") != frway_refs_for("DE") and frway_refs_for("ZZ") == _DEFAULT_FRWAY_REFS)

    # 17. Supported-only catalog filter, fallback catalog, sub-region routing, and PBF bbox reader.
    mix_index = {
        "features": [
            {"properties": {"id": "europe", "name": "Europe"}},
            {"properties": {"id": "north-america", "name": "North America"}},
            {"properties": {"id": "south-america", "name": "South America"}},
            {"properties": {"id": "portugal", "parent": "europe", "name": "Portugal", "iso3166-1:alpha2": ["PT"], "urls": {"pbf": "http://x/pt.pbf"}}},
            {"properties": {"id": "spain", "parent": "europe", "name": "Spain", "iso3166-1:alpha2": ["ES"], "urls": {"pbf": "http://x/es.pbf"}}},
            {"properties": {"id": "galicia", "parent": "spain", "name": "Galicia", "urls": {"pbf": "http://x/ga.pbf"}}},
            {"properties": {"id": "france", "parent": "europe", "name": "France", "iso3166-1:alpha2": ["FR"], "urls": {"pbf": "http://x/fr.pbf"}}},
            {"properties": {"id": "guadeloupe", "parent": "france", "name": "Guadeloupe", "urls": {"pbf": "http://x/gp.pbf"}}},
            {"properties": {"id": "united-kingdom", "parent": "europe", "name": "United Kingdom", "iso3166-1:alpha2": ["GB"], "urls": {"pbf": "http://x/uk.pbf"}}},
            {"properties": {"id": "bermuda", "parent": "united-kingdom", "name": "Bermuda", "urls": {"pbf": "http://x/bm.pbf"}}},
            {"properties": {"id": "azores", "parent": "europe", "name": "Azores", "urls": {"pbf": "http://x/az.pbf"}}},
            {"properties": {"id": "canary-islands", "parent": "europe", "name": "Canary Islands", "urls": {"pbf": "http://x/ic.pbf"}}},
            {"properties": {"id": "brazil", "parent": "south-america", "name": "Brazil", "iso3166-1:alpha2": ["BR"], "urls": {"pbf": "http://x/br.pbf"}}},
            {"properties": {"id": "us", "parent": "north-america", "name": "United States", "iso3166-1:alpha2": ["US"], "urls": {"pbf": "http://x/us.pbf"}}},
            {"properties": {"id": "iceland", "parent": "europe", "name": "Iceland", "iso3166-1:alpha2": ["IS"], "urls": {"pbf": "http://x/is.pbf"}}},
        ]
    }
    sup_cat = parse_geofabrik_index(mix_index)
    check(
        "supported_only_filter",
        set(sup_cat.nodes) == {"portugal", "spain", "galicia", "france", "united-kingdom", "azores", "canary-islands"}
        and "guadeloupe" not in sup_cat.nodes["france"].children
        and "bermuda" not in sup_cat.nodes["united-kingdom"].children,
        str(sorted(sup_cat.nodes)),
    )
    fb_only = build_fallback_catalog()
    check(
        "fallback_supported_only",
        all(n.iso2 in qy8_map_pack.COUNTRIES for n in fb_only.nodes.values())
        and "azores" in fb_only.nodes
        and "canary-islands" in fb_only.nodes
        and "south-america/brazil" not in fb_only.nodes
        and "north-america/us" not in fb_only.nodes,
    )
    check(
        "subregion_routing",
        is_subregion_node(sup_cat.nodes["galicia"]) is True
        and is_subregion_node(sup_cat.nodes["spain"]) is False
        and o2c_country_query(sup_cat.nodes["galicia"]) == "galicia"
        and o2c_country_query(sup_cat.nodes["spain"]) == "ES"
        and o2c_country_query(sup_cat.nodes["azores"]) == "azores",
    )

    # Synthetic OSMHeader PBF bbox check + area_boundary.wkb priority check.
    def _pb_varint(v: int) -> bytes:
        out = bytearray()
        while True:
            b = v & 0x7F
            v >>= 7
            out.append(b | (0x80 if v else 0))
            if not v:
                return bytes(out)

    def _pb_zz(v: int) -> int:
        return (v << 1) if v >= 0 else ((-v << 1) - 1)

    with tempfile.TemporaryDirectory() as td:
        import struct

        bb_msg = b"".join([
            _pb_varint((1 << 3) | 0) + _pb_varint(_pb_zz(-9_500_000_000)),   # left
            _pb_varint((2 << 3) | 0) + _pb_varint(_pb_zz(-6_500_000_000)),   # right
            _pb_varint((3 << 3) | 0) + _pb_varint(_pb_zz(43_800_000_000)),    # top
            _pb_varint((4 << 3) | 0) + _pb_varint(_pb_zz(41_700_000_000)),    # bottom
        ])
        hdr_block = _pb_varint((1 << 3) | 2) + _pb_varint(len(bb_msg)) + bb_msg
        blob = _pb_varint((1 << 3) | 2) + _pb_varint(len(hdr_block)) + hdr_block
        bhdr = (
            _pb_varint((1 << 3) | 2) + _pb_varint(len(b"OSMHeader")) + b"OSMHeader"
            + _pb_varint((3 << 3) | 0) + _pb_varint(len(blob))
        )
        synth_pbf = Path(td) / "synth.osm.pbf"
        synth_pbf.write_bytes(struct.pack(">I", len(bhdr)) + bhdr + blob)
        got_bb = read_pbf_bbox(synth_pbf)
        check(
            "read_pbf_bbox_synth",
            got_bb is not None
            and abs(got_bb[0] - 41.7) < 1e-6
            and abs(got_bb[1] - 43.8) < 1e-6
            and abs(got_bb[2] - (-9.5)) < 1e-6
            and abs(got_bb[3] - (-6.5)) < 1e-6,
            str(got_bb),
        )
        wd = Path(td) / "work"
        (wd / "icons").mkdir(parents=True)
        ab_p = wd / "area_boundary.wkb"
        ib_p = wd / "icons" / "boundary.wkb"
        ab_p.write_bytes(b"A")
        ib_p.write_bytes(b"I")
        _, _, chosen_bnd = _discover_o2c_extras_inputs(wd)
        check("discover_area_boundary_first", chosen_bnd == ab_p, str(chosen_bnd))

    # 18. check_reference_coverage detects missing stripped country data cleanly.
    with tempfile.TemporaryDirectory() as td:
        import struct

        cimg = Path(td) / "compact_pt.img"
        p0_lba = 64
        geom = qy8_map_pack._choose_fat32_geometry(1024 * 1024, 256 * 1024, min_clusters=16, align_sectors=8)
        with cimg.open("wb") as fh:
            pre = bytearray(p0_lba * qy8_sd.SECTOR)
            pre[0x1FE:0x200] = b"\x55\xaa"
            struct.pack_into("<B3xB3xII", pre, 446, 0, 0x0C, p0_lba, geom["total_sectors"])
            fh.write(pre)
            b = qy8_map_pack.Fat32Builder(fh, p0_lba, geom)
            mp = b.mkdir(b.root_clus, "MAPAL001")
            r1 = b.mkdir(b.root_clus, "REFER001")
            b.add_file_bytes(mp, "B30R070R.DAT", b"T" * 64)
            b.add_file_bytes(mp, "B38R070R.DAT", b"T" * 64)
            b.add_file_bytes(r1, "ADDRE027.DAT.cmp", b"P")
            b.add_file_bytes(r1, "ADDRE027.DAT.ind", b"I")
            b.finalize()
        n_pt = RegionNode("europe/portugal", "Portugal", None, "http://x/pt.pbf", "PT")
        n_az = RegionNode("azores", "Azores", None, "http://x/az.pbf", "PT")
        n_es = RegionNode("europe/spain", "Spain", None, "http://x/es.pbf", "ES")
        n_ga = RegionNode("galicia", "Galicia", "spain", "http://x/ga.pbf", "ES")
        cov_pt = check_reference_coverage(cimg, [n_pt])
        cov_az = check_reference_coverage(cimg, [n_az])
        cov_es = check_reference_coverage(cimg, [n_es])
        cov_ga = check_reference_coverage(cimg, [n_ga])
        check("coverage_pt_ok", not cov_pt["missing_search"] and not cov_pt["missing_tiles"], str(cov_pt))
        check("coverage_az_ok", not cov_az["missing_search"] and not cov_az["missing_tiles"], str(cov_az))
        check("coverage_es_blocked", len(cov_es["missing_search"]) == 1 and "ADDRE035" in cov_es["missing_search"][0], str(cov_es))
        check("coverage_ga_blocked", len(cov_ga["missing_search"]) == 1 and "ADDRE035" in cov_ga["missing_search"][0], str(cov_ga))
        check("coverage_error_mentions_stock", "52-tile stock SD card backup" in format_coverage_error(cov_es))

    # 19. Settings persistence, corrupt JSON recovery, EN/PT i18n parity, EULA, disk space, assets.
    with tempfile.TemporaryDirectory() as td:
        scdir = Path(td)
        d0 = load_settings(scdir)
        check("settings_defaults_valid", d0["language"] in UI_STRINGS and d0["opt_house"] == "cities")
        d0["language"] = "pt"
        d0["last_ref_img"] = r"C:\demo\SD_navi.img"
        d0["eula_accepted_version"] = EULA_VERSION
        d0["opt_ev"] = False
        save_settings(scdir, d0)
        d1 = load_settings(scdir)
        check(
            "settings_roundtrip",
            d1["language"] == "pt"
            and d1["last_ref_img"] == r"C:\demo\SD_navi.img"
            and d1["eula_accepted_version"] == EULA_VERSION
            and d1["opt_ev"] is False,
            str(d1),
        )
        (scdir / "settings.json").write_text("{broken json", encoding="utf-8")
        d2 = load_settings(scdir)
        check("settings_corrupt_fallback", d2["opt_house"] == "cities" and d2["eula_accepted_version"] == 0)

        ok_sp, free_out, free_tmp = check_free_space(scdir, scdir, min_gb=0.0)
        bad_sp, _, _ = check_free_space(scdir, scdir, min_gb=1e9)
        check("check_free_space_ok_and_fail", ok_sp is True and free_out > 0 and free_tmp > 0 and bad_sp is False)

    check("i18n_keys_exact_parity", set(UI_STRINGS["en"]) == set(UI_STRINGS["pt"]))
    check("i18n_format_sample", "Portugal" in tr("pt", "sel_summary", names="Portugal", cached=1, missing=0))
    eula = load_eula_text()
    check("eula_required_terms", "GPL-3.0" in eula and "ODbL-1.0" in eula and "BACKUP" in eula.upper())
    check(
        "suggest_output_filename",
        suggest_output_filename([RegionNode("europe/portugal", "Portugal", None, "http://x", "PT")]) == "qy8_portugal.img",
    )
    check("fmt_elapsed", _fmt_elapsed(65) == "01:05" and _fmt_elapsed(3665) == "1:01:05")
    check(
        "bundled_ui_assets_exist",
        resource_path("assets", "osm2leaf.ico").is_file()
        and resource_path("assets", "osm2leaf.png").is_file()
        and resource_path("installer", "EULA.txt").is_file(),
    )

    # 20. Universal QY7 + QY8 helpers: cardinfo inspection, output mode guard, local TOML, recipe TOML.
    with tempfile.TemporaryDirectory() as td:
        import struct

        td_p = Path(td)
        qy7_img = td_p / "qy7.img"
        p0_lba = 64
        geom = qy8_map_pack._choose_fat32_geometry(1024 * 1024, 256 * 1024, min_clusters=16, align_sectors=8)
        with qy7_img.open("wb") as fh:
            pre = bytearray(p0_lba * qy8_sd.SECTOR)
            pre[0x1FE:0x200] = b"\x55\xaa"
            struct.pack_into("<B3xB3xII", pre, 446, 0, 0x0C, p0_lba, geom["total_sectors"])
            fh.write(pre)
            b = qy8_map_pack.Fat32Builder(fh, p0_lba, geom)
            dv = b.mkdir(b.root_clus, "VER_INFO")
            mp = b.mkdir(b.root_clus, "MAPAL001")
            b.add_file_bytes(dv, "HDD_INFO.TXT", b"QSD-302-100\nQSD-357-101\n02-140100-00\nSDC-EUR\n14-01\n")
            b.add_file_bytes(mp, "B58R050R.DAT", b"T" * 64)
            b.finalize()
        info7 = inspect_reference_image(qy7_img)
        check(
            "inspect_qy7_cardinfo",
            info7["series"] == "QY7" and info7["db_info"] == "QSD-302-100" and info7["market"] == "Europe" and info7["lba1_synced"] is False,
            str(info7),
        )
        check("effective_mode_qy7_forced_full", effective_output_mode({"series": "QY7"}, ExtrasOptions(output_mode="compact")) == "full")
        check("effective_mode_qy8_honors_choice", effective_output_mode({"series": "QY8"}, ExtrasOptions(output_mode="full")) == "full" and effective_output_mode({"series": "QY8"}, ExtrasOptions(output_mode="compact")) == "compact")
        check("suggest_filename_qy7", suggest_output_filename([RegionNode("europe/finland", "Finland", None, "http://x", "FI")], series="QY7") == "qy7_finland.img")

        ov7 = write_local_override_toml(td_p / "ov7.toml", "QY7", ExtrasOptions(cameras=True, map_icons=False, ev=True, poi=True, frway=False, cws_url="http://cws.local/gw/"))
        t7 = ov7.read_text(encoding="utf-8")
        check("local_override_qy7", "cws_url = \"http://cws.local/gw/\"" in t7 and "point = true" in t7 and "frway = false" in t7 and "map_icons = false" in t7, t7)
        ov8 = write_local_override_toml(td_p / "ov8.toml", "QY8", ExtrasOptions(cameras=False, map_icons=True))
        t8 = ov8.read_text(encoding="utf-8")
        check("local_override_qy8", "cameras = false" in t8 and "map_icons = true" in t8 and "point =" not in t8, t8)

        rec_txt = generate_recipe_toml("/b.img", "/store", [{"profile": "portugal-qy8", "osm": "/pt.pbf", "local": "/ov.toml"}])
        check("recipe_toml_format", 'base = "/b.img"' in rec_txt and "[[country]]" in rec_txt and 'profile = "portugal-qy8"' in rec_txt, rec_txt)
        n_pt = RegionNode("europe/portugal", "Portugal", None, "http://x", "PT")
        n_es = RegionNode("europe/spain", "Spain", None, "http://x", "ES")
        n_ga = RegionNode("galicia", "Galicia", "spain", "http://x", "ES")
        n_az = RegionNode("azores", "Azores", None, "http://x", "PT")
        check("can_use_recipe_rules", _can_use_recipe([n_pt, n_es]) is True and _can_use_recipe([n_pt]) is False and _can_use_recipe([n_pt, n_ga]) is False and _can_use_recipe([n_pt, n_az]) is False)

    print(f"qy8_map_gui selftest: {passed}/{passed} PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Minimalist QY8 OSM map builder GUI")
    parser.add_argument("--selftest", action="store_true", help="Run headless synthetic tests")
    args = parser.parse_args(argv)
    if args.selftest:
        return run_selftest()
    return _run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
