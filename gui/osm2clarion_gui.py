#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Cross-platform PySide6 desktop GUI for osm2clarion (Clarion QY7 & QY8).

Delegates card inspection, country setup, and map builds directly to
``tools/cardinfo.py``, ``tools/wizard.py``, and ``build.py`` so images built
in the GUI match the command line.

Usage:
  python gui/osm2clarion_gui.py
  python gui/osm2clarion_gui.py --selftest
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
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
if os.path.isdir(TOOLS_DIR) and TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import cardinfo  # noqa: E402
import wizard  # noqa: E402

APP_VERSION = "0.1.0"
EULA_VERSION = 1
MIN_FREE_GB = 16.0
GEOFABRIK_INDEX_URL = "https://download.geofabrik.de/index-v1-nogeom.json"
INDEX_MAX_AGE_SECONDS = 24 * 3600
DOWNLOAD_CHUNK_SIZE = 256 * 1024
USER_AGENT = "osm2clarion-gui/0.1"
SUPPORTED_ISO2: frozenset[str] = frozenset(wizard.ISO_NUMERIC)

_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")
_HTML_TAG_RE = re.compile(r"<[^>]+>")

# Standard Geofabrik Europe slugs used only when the live index is unavailable.
_FALLBACK_COUNTRIES: tuple[tuple[str, str, str], ...] = (
    ("AL", "Albania", "europe/albania"),
    ("AD", "Andorra", "europe/andorra"),
    ("AT", "Austria", "europe/austria"),
    ("BY", "Belarus", "europe/belarus"),
    ("BE", "Belgium", "europe/belgium"),
    ("BA", "Bosnia-Herzegovina", "europe/bosnia-herzegovina"),
    ("BG", "Bulgaria", "europe/bulgaria"),
    ("HR", "Croatia", "europe/croatia"),
    ("CY", "Cyprus", "europe/cyprus"),
    ("CZ", "Czech Republic", "europe/czech-republic"),
    ("DK", "Denmark", "europe/denmark"),
    ("EE", "Estonia", "europe/estonia"),
    ("FO", "Faroe Islands", "europe/faroe-islands"),
    ("FI", "Finland", "europe/finland"),
    ("FR", "France", "europe/france"),
    ("DE", "Germany", "europe/germany"),
    ("GB", "Great Britain", "europe/great-britain"),
    ("GR", "Greece", "europe/greece"),
    ("HU", "Hungary", "europe/hungary"),
    ("IS", "Iceland", "europe/iceland"),
    ("IE", "Ireland and Northern Ireland", "europe/ireland-and-northern-ireland"),
    ("IM", "Isle of Man", "europe/isle-of-man"),
    ("IT", "Italy", "europe/italy"),
    ("LV", "Latvia", "europe/latvia"),
    ("LI", "Liechtenstein", "europe/liechtenstein"),
    ("LT", "Lithuania", "europe/lithuania"),
    ("LU", "Luxembourg", "europe/luxembourg"),
    ("MD", "Moldova", "europe/moldova"),
    ("MC", "Monaco", "europe/monaco"),
    ("ME", "Montenegro", "europe/montenegro"),
    ("NL", "Netherlands", "europe/netherlands"),
    ("MK", "North Macedonia", "europe/macedonia"),
    ("NO", "Norway", "europe/norway"),
    ("PL", "Poland", "europe/poland"),
    ("PT", "Portugal", "europe/portugal"),
    ("RO", "Romania", "europe/romania"),
    ("RS", "Serbia", "europe/serbia"),
    ("SK", "Slovakia", "europe/slovakia"),
    ("SI", "Slovenia", "europe/slovenia"),
    ("ES", "Spain", "europe/spain"),
    ("SE", "Sweden", "europe/sweden"),
    ("CH", "Switzerland", "europe/switzerland"),
    ("TR", "Turkey", "europe/turkey"),
    ("UA", "Ukraine", "europe/ukraine"),
)

_FALLBACK_EULA_TEXT = (
    "osm2clarion — License, Map Data & Safety Notice\n\n"
    "Software licensed under GNU GPL-3.0-or-later.\n"
    "Map data (c) OpenStreetMap contributors (ODbL-1.0), extracts by Geofabrik.\n\n"
    "SAFETY & BACKUP DISCLAIMER:\n"
    "- Keep a full, read-only .img backup of your original SD card before writing anything.\n"
    "- QY7 SD cards carry Windows CE ROM images and use an SD CMD42 password from the unit.\n"
    "- QY8 SD cards are CID-locked; keep your factory backup safely so you can revert.\n"
    "- Never operate navigation menus while driving. Always obey road signs.\n"
    "- Provided AS IS without warranty of any kind.\n"
)

UI_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "win_title": "osm2clarion",
        "subtitle": "Clarion QY7 & QY8 Map Builder · Nissan Leaf & e-NV200 · v{ver}",
        "btn_eula": "License / Safety",
        "btn_about": "About",
        "frame_ref": "1. Base SD Card Image",
        "lbl_img_path": "Image path:",
        "btn_browse": "Browse...",
        "ref_none": "Select a read-only whole-card backup (.img) from your QY7 or QY8 unit.",
        "ref_inspecting": "Inspecting card image with cardinfo.py...",
        "ref_ok": "● {series} card: {details} · {tiles} tiles · {size}",
        "ref_invalid": "✖ Invalid card image: {err}",
        "frame_map": "2. Country Selection (Geofabrik / OpenStreetMap)",
        "lbl_select_map": "Filter:",
        "filter_placeholder": "Filter countries (e.g. Portugal, Finland, Spain)...",
        "btn_clear_sel": "Clear Selection",
        "sel_none": "No countries selected.",
        "sel_summary": "Selected: {names} ({cached} cached, {missing} to download)",
        "frame_opts": "3. Build Options",
        "opt_cameras": "Speed cameras",
        "opt_map_icons": "Map facility icons",
        "opt_point": "POI search (QY7)",
        "opt_ev": "EV charging stations (QY7)",
        "opt_frway": "Motorway exits (QY7)",
        "lbl_qy7_hint": "POI, EV, and motorway exit layers are currently built on QY7 cards only; QY8 keeps existing search data.",
        "lbl_cws_url": "CARWINGS URL:",
        "cws_placeholder": "Optional (leave empty to keep card default)",
        "opt_use_store": "Reuse build store cache (build.py --recipe)",
        "cache_empty": "Store cache: empty",
        "cache_info": "Store cache: {countries} country(ies), {cells} cell(s), {size}",
        "btn_clear_cache": "Clear Cache",
        "frame_prog": "4. Progress & Build Log",
        "btn_open_out": "Open Folder",
        "status_ready": "Ready",
        "btn_cancel": "Cancel",
        "btn_download": "Download",
        "btn_build": "Build Image",
        "eula_title": "License, Map Data & Safety Notice",
        "eula_check": "I have read and accept the license terms and automotive safety notice.",
        "eula_accept": "Accept & Continue",
        "eula_decline": "Decline & Exit",
        "eula_close": "Close",
        "about_title": "About osm2clarion",
        "about_body": (
            "osm2clarion v{ver}\n\n"
            "Desktop builder for Clarion QY7 and QY8 navigation SD cards\n"
            "(Nissan Leaf & e-NV200).\n\n"
            "Runs the same tools/cardinfo.py and build.py pipeline as the CLI.\n\n"
            "Software: GPL-3.0-or-later\n"
            "Map data: © OpenStreetMap contributors (ODbL-1.0)\n"
            "Extracts: Geofabrik GmbH\n\n"
            "https://github.com/albertbm/osm2clarion"
        ),
        "dlg_no_ref_title": "No base card",
        "dlg_no_ref_body": "Select a base QY7 or QY8 SD card image first.",
        "dlg_no_map_title": "No country selected",
        "dlg_no_map_body": "Select at least one country first.",
        "dlg_dl_title": "Download required",
        "dlg_dl_body": "Download {cnt} missing OSM extract(s) ({names}) before building?",
        "dlg_save_title": "Save built card image",
        "dlg_bad_out_title": "Invalid output path",
        "dlg_space_title": "Low disk space",
        "dlg_space_body": (
            "Building a full card image needs at least {need:.0f} GB of free space.\n\n"
            "Output folder free: {out_free}\n"
            "Temp folder free: {tmp_free}\n\n"
            "Continue anyway?"
        ),
        "dlg_cache_empty_title": "Store cache empty",
        "dlg_cache_empty_body": "There is no cached build store data to clear.",
        "dlg_cache_clear_title": "Clear build store",
        "dlg_cache_clear_body": (
            "Delete the build store ({countries} country(ies), {cells} cell(s), {size})?\n"
            "Downloaded OSM .pbf extracts will be kept."
        ),
        "dlg_done_title": "Build complete",
        "dlg_done_body": "Successfully built:\n{path}\n\nSize: {size}\nElapsed: {elapsed}\n\nOpen output folder now?",
        "dlg_open_err": "Cannot open folder",
        "status_dl_done": "Ready — downloaded {cnt} extract(s)",
        "status_dl_cancel": "Download cancelled",
        "status_dl_err": "Download error: {err}",
        "status_build_cancel": "Build cancelled",
        "status_build_err": "Build error: {err}",
        "status_cancelling": "Cancelling...",
        "status_cache_cleared": "Cleared build store ({size} freed)",
        "status_ready_ref": "Ready — {series} ({size})",
        "status_qy8_note": "Note: Country updates are untested on QY8 hardware. Test carefully before relying on the card.",
    },
    "pt": {
        "win_title": "osm2clarion",
        "subtitle": "Construtor de Mapas Clarion QY7 & QY8 · Nissan Leaf & e-NV200 · v{ver}",
        "btn_eula": "Licença / Segurança",
        "btn_about": "Sobre",
        "frame_ref": "1. Imagem Base do Cartão SD",
        "lbl_img_path": "Caminho:",
        "btn_browse": "Procurar...",
        "ref_none": "Selecione uma cópia completa (.img, só leitura) do seu cartão SD QY7 ou QY8.",
        "ref_inspecting": "A inspecionar imagem com cardinfo.py...",
        "ref_ok": "● Cartão {series}: {details} · {tiles} tiles · {size}",
        "ref_invalid": "✖ Imagem inválida: {err}",
        "frame_map": "2. Seleção de Países (Geofabrik / OpenStreetMap)",
        "lbl_select_map": "Filtrar:",
        "filter_placeholder": "Filtrar países (ex.: Portugal, Finlândia, Espanha)...",
        "btn_clear_sel": "Limpar Seleção",
        "sel_none": "Nenhum país selecionado.",
        "sel_summary": "Selecionado: {names} ({cached} em cache, {missing} por transferir)",
        "frame_opts": "3. Opções de Compilação",
        "opt_cameras": "Radares de velocidade",
        "opt_map_icons": "Ícones de locais no mapa",
        "opt_point": "Pesquisa de POIs (QY7)",
        "opt_ev": "Postos de carregamento EV (QY7)",
        "opt_frway": "Saídas de autoestrada (QY7)",
        "lbl_qy7_hint": "POIs, postos EV e saídas de autoestrada só são gerados em cartões QY7; QY8 mantém os dados de pesquisa atuais.",
        "lbl_cws_url": "URL CARWINGS:",
        "cws_placeholder": "Opcional (vazio mantém definição do cartão)",
        "opt_use_store": "Reutilizar cache de compilação (build.py --recipe)",
        "cache_empty": "Cache store: vazia",
        "cache_info": "Cache store: {countries} país(es), {cells} célula(s), {size}",
        "btn_clear_cache": "Limpar Cache",
        "frame_prog": "4. Progresso e Registo de Compilação",
        "btn_open_out": "Abrir Pasta",
        "status_ready": "Pronto",
        "btn_cancel": "Cancelar",
        "btn_download": "Transferir",
        "btn_build": "Gerar Imagem",
        "eula_title": "Licença, Dados de Mapa e Aviso de Segurança",
        "eula_check": "Li e aceito os termos da licença e o aviso de segurança automóvel.",
        "eula_accept": "Aceitar e Continuar",
        "eula_decline": "Recusar e Sair",
        "eula_close": "Fechar",
        "about_title": "Sobre osm2clarion",
        "about_body": (
            "osm2clarion v{ver}\n\n"
            "Construtor gráfico para cartões SD Clarion QY7 e QY8\n"
            "(Nissan Leaf & e-NV200).\n\n"
            "Executa exatamente os mesmos tools/cardinfo.py e build.py que a linha de comandos.\n\n"
            "Software: GPL-3.0-or-later\n"
            "Dados do mapa: © OpenStreetMap contributors (ODbL-1.0)\n"
            "Extratos: Geofabrik GmbH\n\n"
            "https://github.com/albertbm/osm2clarion"
        ),
        "dlg_no_ref_title": "Sem cartão base",
        "dlg_no_ref_body": "Selecione primeiro uma imagem base QY7 ou QY8.",
        "dlg_no_map_title": "Nenhum país selecionado",
        "dlg_no_map_body": "Selecione primeiro pelo menos um país.",
        "dlg_dl_title": "Transferência necessária",
        "dlg_dl_body": "Transferir {cnt} extrato(s) OSM em falta ({names}) antes de compilar?",
        "dlg_save_title": "Guardar imagem compilada",
        "dlg_bad_out_title": "Caminho de saída inválido",
        "dlg_space_title": "Pouco espaço em disco",
        "dlg_space_body": (
            "Gerar uma imagem completa requer pelo menos {need:.0f} GB livres.\n\n"
            "Espaço livre no destino: {out_free}\n"
            "Espaço livre temporário: {tmp_free}\n\n"
            "Continuar mesmo assim?"
        ),
        "dlg_cache_empty_title": "Cache store vazia",
        "dlg_cache_empty_body": "Não existem dados em cache para limpar.",
        "dlg_cache_clear_title": "Limpar cache store",
        "dlg_cache_clear_body": (
            "Apagar a cache store ({countries} país(es), {cells} célula(s), {size})?\n"
            "Os ficheiros OSM .pbf transferidos serão mantidos."
        ),
        "dlg_done_title": "Compilação concluída",
        "dlg_done_body": "Imagem criada com sucesso:\n{path}\n\nTamanho: {size}\nTempo: {elapsed}\n\nAbrir pasta de destino agora?",
        "dlg_open_err": "Não foi possível abrir a pasta",
        "status_dl_done": "Pronto — transferido(s) {cnt} extrato(s)",
        "status_dl_cancel": "Transferência cancelada",
        "status_dl_err": "Erro na transferência: {err}",
        "status_build_cancel": "Compilação cancelada",
        "status_build_err": "Erro na compilação: {err}",
        "status_cancelling": "A cancelar...",
        "status_cache_cleared": "Cache store limpa ({size} libertados)",
        "status_ready_ref": "Pronto — {series} ({size})",
        "status_qy8_note": "Nota: Atualizações de país em QY8 ainda não foram testadas em estrada. Teste com cuidado.",
    },
}


class CancelledError(RuntimeError):
    """Raised when the user cancels an active download or build operation."""


class SubprocessFailedError(RuntimeError):
    """Raised when a streamed subprocess exits non-zero, retaining tail output."""

    def __init__(self, message: str, lines: list[str]):
        super().__init__(message)
        self.lines = lines


def resource_path(*parts: str) -> Path:
    """Resolve bundled data paths both from source checkout and PyInstaller."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath(*parts)


def default_cache_dir() -> Path:
    """Return platform-appropriate cache/config directory for osm2clarion GUI."""
    env_dir = os.environ.get("OSM2CLARION_CACHE_DIR")
    if env_dir:
        return Path(env_dir)
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            return Path(local_app) / "osm2clarion"
        return Path.home() / "AppData" / "Local" / "osm2clarion"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "osm2clarion"
    xdg = os.environ.get("XDG_CACHE_HOME")
    if xdg:
        return Path(xdg) / "osm2clarion"
    return Path.home() / ".cache" / "osm2clarion"


def detect_default_language() -> str:
    try:
        loc = locale.getdefaultlocale()[0] or ""  # type: ignore[deprecated]
    except Exception:
        loc = ""
    return "pt" if loc.lower().startswith("pt") else "en"


def tr(lang: str, key: str, **kwargs) -> str:
    table = UI_STRINGS.get(lang, UI_STRINGS["en"])
    tpl = table.get(key) or UI_STRINGS["en"].get(key, key)
    return tpl.format(**kwargs) if kwargs else tpl


def load_eula_text() -> str:
    p = resource_path("installer", "EULA.txt")
    if p.is_file():
        try:
            return p.read_text(encoding="utf-8")
        except OSError:
            pass
    return _FALLBACK_EULA_TEXT


def _default_settings() -> dict:
    return {
        "language": detect_default_language(),
        "last_ref_img": "",
        "last_out_dir": "",
        "opt_cameras": False,
        "opt_map_icons": False,
        "opt_point": True,
        "opt_ev": False,
        "opt_frway": False,
        "opt_use_store": True,
        "cws_url": "",
        "eula_accepted_version": 0,
        "window_geometry": "920x720",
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


def _normalize_text(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.casefold().strip()


def _clean_region_name(name: str) -> str:
    cleaned = _HTML_TAG_RE.sub(" ", name)
    return re.sub(r"\s+", " ", cleaned).strip()


def _fmt_bytes(n: int) -> str:
    val = float(max(0, n))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{n} B"


def _fmt_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"{hrs:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _win_no_window_kwargs() -> dict:
    if os.name == "nt":
        flag = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if flag:
            return {"creationflags": flag}
    return {}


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
    """Build a friendly default output image name from selected countries."""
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
    """Open the OS file manager highlighting ``path`` (or its parent directory)."""
    p = Path(path)
    if os.name == "nt":
        if p.is_file():
            subprocess.Popen(["explorer", f"/select,{p}"], **_win_no_window_kwargs())
        else:
            os.startfile(str(p if p.is_dir() else p.parent))  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        if p.is_file():
            subprocess.Popen(["open", "-R", str(p)])
        else:
            subprocess.Popen(["open", str(p if p.is_dir() else p.parent)])
    else:
        target = p if p.is_dir() else p.parent
        subprocess.Popen(["xdg-open", str(target)])


# ---------------------------------------------------------------------------
# Reference card inspection (delegated directly to tools/cardinfo.py)
# ---------------------------------------------------------------------------

def inspect_reference_image(path: Path) -> dict:
    """Inspect a QY7 or QY8 whole-card image read-only via ``tools/cardinfo.py``."""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"reference image not found: {p}")
    try:
        ci = cardinfo.read(str(p))
    except cardinfo.CardError as exc:
        raise ValueError(str(exc)) from exc
    if ci.japanese:
        raise ValueError(
            f"Japanese {ci.series or 'Clarion'} cards ({ci.db_code or 'JPN'}) are not supported."
        )
    if ci.series not in ("QY7", "QY8"):
        raise ValueError(f"unsupported card series: {ci.series!r}")
    return {
        "size_bytes": ci.size,
        "series": ci.series,
        "generation": ci.generation,
        "app": ci.app or "",
        "market": ci.market or "",
        "japanese": bool(ci.japanese),
        "data_version": ci.data_version or "",
        "db_code": ci.db_code or "",
        "db_year": ci.db_year,
        "db_release": ci.db_release,
        "stock_size": bool(ci.stock_size),
        "tile_count": int(ci.tiles),
        "free_bytes": ci.free_bytes,
        "notes": list(ci.notes),
    }


def min_free_gb_for(ref_info: dict | None) -> float:
    """Recommended free disk space in GiB scaled to the base card size."""
    if ref_info and ref_info.get("size_bytes"):
        ref_gb = float(ref_info["size_bytes"]) / (1024 ** 3)
        return max(8.0, round(ref_gb * 1.25, 1))
    return MIN_FREE_GB


# ---------------------------------------------------------------------------
# Geofabrik country catalog & PBF downloader
# ---------------------------------------------------------------------------

@dataclass
class RegionNode:
    id: str
    name: str
    pbf_url: str
    iso2: str
    parent_id: str | None = None
    children: list[str] = field(default_factory=list)


class RegionCatalog:
    def __init__(self, nodes: dict[str, RegionNode], roots: list[str]):
        self.nodes = nodes
        self.roots = roots

    def all_nodes(self) -> list[RegionNode]:
        return [self.nodes[nid] for nid in self.roots if nid in self.nodes]


class SelectionState:
    """Track checked country IDs and filter visibility."""

    def __init__(self, catalog: RegionCatalog):
        self.catalog = catalog
        self._checked: set[str] = set()

    def toggle(self, node_id: str) -> None:
        if node_id not in self.catalog.nodes:
            return
        if node_id in self._checked:
            self._checked.discard(node_id)
        else:
            self._checked.add(node_id)

    def set_checked(self, node_id: str, checked: bool) -> None:
        if node_id not in self.catalog.nodes:
            return
        if checked:
            self._checked.add(node_id)
        else:
            self._checked.discard(node_id)

    def is_checked(self, node_id: str) -> bool:
        return node_id in self._checked

    def clear(self) -> None:
        self._checked.clear()

    def selected_nodes(self) -> list[RegionNode]:
        return [
            self.catalog.nodes[nid]
            for nid in self.catalog.roots
            if nid in self._checked and nid in self.catalog.nodes
        ]

    def retain_known(self, valid_ids: set[str]) -> None:
        self._checked.intersection_update(valid_ids)

    def filter_visible(self, query: str) -> list[str]:
        q = _normalize_text(query)
        if not q:
            return list(self.catalog.roots)
        out: list[str] = []
        for nid in self.catalog.roots:
            node = self.catalog.nodes[nid]
            if (
                q in _normalize_text(node.name)
                or q in _normalize_text(node.iso2)
                or q in _normalize_text(node.id)
            ):
                out.append(nid)
        return out


def _extract_iso2(raw: object) -> str | None:
    if isinstance(raw, str) and len(raw) == 2 and raw.isalpha():
        return raw.upper()
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and len(item) == 2 and item.isalpha():
                return item.upper()
    return None


def parse_geofabrik_index(data: dict, *, supported_only: bool = True) -> RegionCatalog:
    """Parse Geofabrik ``index-v1-nogeom.json`` into a flat country catalog.

    Only features that carry their own ``iso3166-1:alpha2`` code and a PBF URL
    are included, matching ``tools/wizard.py``'s country-level requirement.
    """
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
        iso2 = _extract_iso2(props.get("iso3166-1:alpha2"))
        if not iso2:
            continue
        urls = props.get("urls") if isinstance(props.get("urls"), dict) else {}
        pbf_url = urls.get("pbf") if isinstance(urls.get("pbf"), str) else ""
        if not pbf_url:
            continue
        if supported_only and iso2 not in SUPPORTED_ISO2:
            continue
        nodes[nid] = RegionNode(
            id=nid,
            name=_clean_region_name(name),
            pbf_url=pbf_url,
            iso2=iso2,
        )

    roots = sorted(nodes.keys(), key=lambda nid: _normalize_text(nodes[nid].name))
    return RegionCatalog(nodes, roots)


def build_fallback_catalog() -> RegionCatalog:
    """Offline fallback catalog of European countries supported by ``wizard.ISO_NUMERIC``."""
    nodes: dict[str, RegionNode] = {}
    for iso2, name, rel in _FALLBACK_COUNTRIES:
        if iso2 not in SUPPORTED_ISO2:
            continue
        pbf_url = f"https://download.geofabrik.de/{rel}-latest.osm.pbf"
        nodes[rel] = RegionNode(id=rel, name=name, pbf_url=pbf_url, iso2=iso2)
    roots = sorted(nodes.keys(), key=lambda nid: _normalize_text(nodes[nid].name))
    return RegionCatalog(nodes, roots)


def load_or_fetch_catalog(cache_dir: Path, allow_network: bool = True) -> RegionCatalog:
    """Load cached Geofabrik index, refreshing when stale if ``allow_network`` is True."""
    cdir = Path(cache_dir)
    idx_path = cdir / "geofabrik-index-nogeom.json"
    if idx_path.is_file():
        age = time.time() - idx_path.stat().st_mtime
        if age < INDEX_MAX_AGE_SECONDS or not allow_network:
            try:
                raw = json.loads(idx_path.read_text(encoding="utf-8"))
                return parse_geofabrik_index(raw, supported_only=True)
            except Exception:
                pass
    if allow_network:
        try:
            cdir.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(GEOFABRIK_INDEX_URL, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=30) as resp:
                body = resp.read()
            raw = json.loads(body.decode("utf-8"))
            cat = parse_geofabrik_index(raw, supported_only=True)
            part = idx_path.with_name(idx_path.name + ".part")
            part.write_bytes(body)
            os.replace(part, idx_path)
            return cat
        except Exception:
            if idx_path.is_file():
                try:
                    raw = json.loads(idx_path.read_text(encoding="utf-8"))
                    return parse_geofabrik_index(raw, supported_only=True)
                except Exception:
                    pass
    return build_fallback_catalog()


def pbf_cache_path(cache_dir: Path, node: RegionNode) -> Path:
    safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", node.id.replace("/", "_"))
    return Path(cache_dir) / "pbf" / f"{safe_id}-latest.osm.pbf"


def download_pbfs(
    targets: list[RegionNode],
    cache_dir: Path,
    on_progress: Callable[[str], None],
    cancel_event: threading.Event,
    on_percent: Callable[[float], None] | None = None,
) -> list[Path]:
    """Download missing Geofabrik PBF extracts atomically into ``cache_dir/pbf``."""
    if not targets:
        raise ValueError("no countries selected")
    pbf_dir = Path(cache_dir) / "pbf"
    pbf_dir.mkdir(parents=True, exist_ok=True)
    results: list[Path] = []

    for idx, node in enumerate(targets, start=1):
        if cancel_event.is_set():
            raise CancelledError("download cancelled")
        if not node.pbf_url:
            raise ValueError(f"country has no PBF URL: {node.name}")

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
# Upstream build store cache (build.py --recipe)
# ---------------------------------------------------------------------------

def store_dir_path(cache_dir: Path | None = None) -> Path:
    return (Path(cache_dir) if cache_dir is not None else default_cache_dir()) / "store"


def store_cache_stats(cache_dir: Path | None = None) -> tuple[int, int, int]:
    """Return ``(country_count, cell_count, total_bytes)`` under ``cache_dir/store``."""
    root = store_dir_path(cache_dir)
    if not root.is_dir():
        return 0, 0, 0
    countries_dir = root / "countries"
    cells_dir = root / "cells"
    country_count = sum(1 for p in countries_dir.iterdir() if p.is_dir()) if countries_dir.is_dir() else 0
    cell_count = sum(1 for p in cells_dir.iterdir() if p.is_dir()) if cells_dir.is_dir() else 0
    total = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            try:
                total += (Path(dirpath) / fn).stat().st_size
            except OSError:
                pass
    return country_count, cell_count, total


def clear_store_cache(cache_dir: Path | None = None) -> int:
    """Remove ``cache_dir/store`` and return bytes freed."""
    _, _, before = store_cache_stats(cache_dir)
    root = store_dir_path(cache_dir)
    if root.is_dir():
        shutil.rmtree(root, ignore_errors=True)
    return before


# ---------------------------------------------------------------------------
# Build options, TOML config generators, and build.py runner
# ---------------------------------------------------------------------------

@dataclass
class BuildOptions:
    """Area-mode options supported directly by ``build.py``."""

    cameras: bool = False
    map_icons: bool = False
    point: bool = True
    ev: bool = False
    frway: bool = False
    cws_url: str = ""
    use_store: bool = True

    def validate(self) -> None:
        url = self.cws_url.strip()
        if url and any(ch.isspace() for ch in url):
            raise ValueError("CARWINGS URL must not contain whitespace or newlines")


def _toml_quote(value: str) -> str:
    return json.dumps(str(value))


def write_local_override_toml(path: Path, series: str, options: BuildOptions) -> Path:
    """Write a ``--local`` TOML containing only keys read by ``build.py`` in area mode."""
    options.validate()
    lines: list[str] = []
    cws = options.cws_url.strip()
    if cws:
        lines.append(f"cws_url = {_toml_quote(cws)}")
        lines.append("")
    lines.extend([
        "[build]",
        f"cameras = {'true' if options.cameras else 'false'}",
        f"map_icons = {'true' if options.map_icons else 'false'}",
    ])
    if (series or "QY8").upper() == "QY7":
        lines.extend([
            f"point = {'true' if options.point else 'false'}",
            f"ev = {'true' if options.ev else 'false'}",
            f"frway = {'true' if options.frway else 'false'}",
        ])
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return target


def generate_recipe_toml(base_img: str, store_dir: str, entries: list[dict]) -> str:
    """Build a ``build.py --recipe`` TOML file."""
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


def win_to_wsl_path(path: Path) -> str:
    """Convert a Windows drive path to ``/mnt/<drive>/...``; leave POSIX paths as-is."""
    s = str(path)
    m = _WIN_DRIVE_RE.match(s)
    if not m:
        return s.replace("\\", "/")
    return f"/mnt/{m.group(1).lower()}/{m.group(2).replace(chr(92), '/')}"


def validate_output_path(ref_img: Path, out_img: Path) -> None:
    """Ensure the output image never overwrites the base card image."""
    if Path(out_img).resolve() == Path(ref_img).resolve():
        raise ValueError("output image path must differ from the base card image")


def extract_allow_neighbour_arg(lines: list[str]) -> str | None:
    """Extract the CSV argument suggested by ``build.py init``'s ``--allow-neighbour``."""
    for line in reversed(lines):
        m = re.search(r"--allow-neighbour\s+([A-Za-z0-9_,-]+)", line)
        if m:
            return m.group(1)
    return None


def _find_generated_profile(local_dir: Path, iso2: str) -> Path:
    """Locate the ``*.profile.toml`` written by ``build.py init``."""
    if local_dir.is_dir():
        matches = sorted(local_dir.glob("*.profile.toml"))
        if matches:
            return matches[0]
    return local_dir / f"{iso2.lower()}.profile.toml"


_PHASE_FRAC: dict[str, float] = {
    "factory": 0.05,
    "osm": 0.12,
    "strip": 0.22,
    "roads": 0.35,
    "coarse": 0.48,
    "sec4": 0.56,
    "background": 0.64,
    "cameras": 0.72,
    "icons": 0.76,
    "icode": 0.79,
    "addr": 0.82,
    "inter": 0.87,
    "point": 0.89,
    "ev": 0.91,
    "frway": 0.92,
    "master": 0.94,
    "card": 0.96,
    "neighbours": 0.97,
    "font": 0.98,
    "cws": 0.99,
    "check": 0.995,
}


def estimate_pipeline_progress(line: str, step_idx: int = 1, total_steps: int = 1) -> float | None:
    """Estimate overall progress percentage from ``build.py`` step headers."""
    s = line.strip()
    m = re.match(r"^=====\s+([A-Za-z0-9_.-]+)", s)
    if not m:
        return None
    name = m.group(1).lower()
    if name.startswith("country."):
        base_f = 0.05
    elif name.startswith("cell.") or name.startswith("cells "):
        base_f = 0.30
    elif "." in name:
        tail = name.rsplit(".", 1)[-1]
        base_f = _PHASE_FRAC.get(tail, 0.85)
    else:
        base_f = _PHASE_FRAC.get(name, -1.0)
    if base_f < 0.0:
        return None
    tot = max(1, total_steps)
    idx = max(1, min(step_idx, tot))
    return min(99.5, ((idx - 1) + base_f) * 100.0 / tot)


def _candidate_native_backends(
    app_dir: Path,
    *,
    extra_dirs: list[Path] | None = None,
    is_frozen: bool | None = None,
) -> list[tuple[Path, list[Path]]]:
    """Return ordered ``(repo_dir, [python_exe_candidates])`` tuples to probe."""
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else is_frozen
    dirs: list[Path] = []
    if extra_dirs:
        dirs.extend(extra_dirs)
    if frozen:
        dirs.append(app_dir / "osm2clarion")
    dirs.append(app_dir)

    seen: set[str] = set()
    out: list[tuple[Path, list[Path]]] = []
    for d in dirs:
        key = str(d)
        if key in seen:
            continue
        seen.add(key)
        pys: list[Path] = [
            app_dir / "python" / "python.exe",
            d / ".venv" / "Scripts" / "python.exe",
            d / ".venv" / "bin" / "python",
        ]
        if not frozen:
            pys.append(Path(sys.executable))
        out.append((d, pys))
    return out


def _probe_python_deps(py_exe: str) -> bool:
    try:
        r = subprocess.run(
            [py_exe, "-c", "import osmium, shapely, numpy"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
            **_win_no_window_kwargs(),
        )
        return r.returncode == 0
    except Exception:
        return False


def detect_osm2clarion_backend(
    app_dir: Path | None = None,
    *,
    is_frozen: bool | None = None,
) -> dict:
    """Locate a working ``osm2clarion`` checkout and Python interpreter (native or WSL2)."""
    frozen = bool(getattr(sys, "frozen", False)) if is_frozen is None else is_frozen
    eff_app_dir = (
        app_dir
        if app_dir is not None
        else (Path(sys.executable).resolve().parent if frozen else Path(__file__).resolve().parent.parent)
    )
    extra: list[Path] = []
    env_dir = os.environ.get("OSM2CLARION_DIR")
    if env_dir:
        extra.append(Path(env_dir))

    for cand, py_candidates in _candidate_native_backends(
        eff_app_dir, extra_dirs=extra, is_frozen=frozen
    ):
        if not (cand / "build.py").is_file():
            continue
        for py in py_candidates:
            if py.is_file() and _probe_python_deps(str(py)):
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
        "Could not find a working osm2clarion environment (osmium, shapely, numpy). "
        "Run `uv sync` in the repository checkout, or set OSM2CLARION_DIR."
    )


def _pick_error_summary(
    lines: list[str], rc: int, fail_names: list[str] | None = None
) -> str:
    if fail_names:
        return f"check failed: {', '.join(fail_names)} (see last_build.log)"
    if not lines:
        return f"exit code {rc}"
    for line in reversed(lines):
        if "CalledProcessError" in line:
            m = re.search(r"([A-Za-z0-9_]+\.py)", line)
            if m:
                return f"{m.group(1)} failed (see last_build.log)"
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
) -> list[str]:
    if cancel_event.is_set():
        raise CancelledError("build cancelled")
    env = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "OSM2CLARION_HIDE_CONSOLE": "1",
    }
    log_fh = None
    try:
        log_dir = default_cache_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        log_fh = (log_dir / "last_build.log").open("a", encoding="utf-8", errors="replace")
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
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                raise CancelledError("build cancelled")
            line = raw_line.rstrip("\r\n")
            if log_fh is not None:
                try:
                    log_fh.write(line + "\n")
                    log_fh.flush()
                except OSError:
                    pass
            if line:
                last_lines.append(line)
                if len(last_lines) > 200:
                    del last_lines[0]
                m_fail = re.match(r"\[FAIL\]\s+([A-Za-z0-9_.-]+)", line)
                if m_fail and m_fail.group(1) not in fail_names:
                    fail_names.append(m_fail.group(1))
                on_progress(line)
        rc = proc.wait()
        if cancel_event.is_set():
            raise CancelledError("build cancelled")
        if rc != 0:
            raise SubprocessFailedError(
                _pick_error_summary(last_lines, rc, fail_names), last_lines
            )
        return last_lines
    finally:
        proc_holder.clear()
        if log_fh is not None:
            try:
                log_fh.close()
            except OSError:
                pass


def run_build_pipeline(
    ref_img: Path,
    out_img: Path,
    targets: list[RegionNode],
    pbf_paths: list[Path],
    on_progress: Callable[[str], None],
    cancel_event: threading.Event,
    proc_holder: list,
    options: BuildOptions | None = None,
    on_percent: Callable[[float], None] | None = None,
    cache_dir: Path | None = None,
) -> dict:
    """Build a full QY7 or QY8 card image via ``build.py``."""
    ref_img = Path(ref_img)
    out_img = Path(out_img)
    validate_output_path(ref_img, out_img)
    ref_info = inspect_reference_image(ref_img)
    if options is None:
        options = BuildOptions()
    options.validate()

    if len(targets) != len(pbf_paths) or not targets:
        raise ValueError("matching non-empty targets and PBF paths are required")

    series = ref_info["series"]
    eff_cache_dir = Path(cache_dir) if cache_dir is not None else default_cache_dir()
    backend = detect_osm2clarion_backend()
    mode = backend["mode"]
    o2c_dir = backend["dir"]
    o2c_py = backend["python"]

    last_pct = [0.0]

    def _emit(line: str) -> None:
        on_progress(line)
        if on_percent is not None:
            est = estimate_pipeline_progress(line, 1, 1)
            if est is not None and est >= last_pct[0]:
                last_pct[0] = est
                on_percent(est)

    _emit(f"Using {mode} osm2clarion at {o2c_dir} (series={series})")
    if series == "QY8":
        _emit("Note: Country updates are untested on QY8 hardware. Check the card before relying on it.")
    else:
        _emit(
            "QY7 card detected. Re-lock the finished SD card with your unit's CMD42 password before inserting it."
        )

    use_recipe = len(targets) >= 2 or options.use_store
    stage_id = f"osm2clarion_gui_{os.getpid()}_{int(time.time())}"
    wsl_stage = f"/tmp/{stage_id}"
    native_stage = Path(tempfile.mkdtemp(prefix=f"{stage_id}_"))

    def _run_o2c(args: list[str]) -> list[str]:
        if mode == "wsl":
            cmd = ["wsl", "--", o2c_py, f"{o2c_dir}/build.py", *args]
            return _stream_subprocess(cmd, _emit, cancel_event, proc_holder)
        cmd = [o2c_py, str(Path(o2c_dir) / "build.py"), *args]
        return _stream_subprocess(cmd, _emit, cancel_event, proc_holder, cwd=o2c_dir)

    def _run_o2c_init(init_args: list[str]) -> None:
        try:
            _run_o2c(init_args)
        except SubprocessFailedError as exc:
            nbr = extract_allow_neighbour_arg(exc.lines)
            if not nbr:
                raise
            _emit(
                f"Note: tile cells overlap neighbour(s) ({nbr}). "
                f"Retrying init with --allow-neighbour {nbr}."
            )
            _run_o2c([*init_args, "--allow-neighbour", nbr])

    try:
        override_host = write_local_override_toml(native_stage / "gui_override.toml", series, options)
        out_img.parent.mkdir(parents=True, exist_ok=True)

        if mode == "wsl":
            base_arg = win_to_wsl_path(ref_img.resolve())
            build_out = f"{wsl_stage}/out.img"
            work_arg = f"{wsl_stage}/work"
            override_arg = win_to_wsl_path(override_host.resolve())
            store_arg = win_to_wsl_path(store_dir_path(eff_cache_dir).resolve())
            _stream_subprocess(
                ["wsl", "--", "bash", "-lc", f"mkdir -p '{wsl_stage}' '{work_arg}' '{store_arg}'"],
                _emit,
                cancel_event,
                proc_holder,
            )
        else:
            base_arg = str(ref_img.resolve())
            build_out = str(out_img.resolve())
            work_arg = str(native_stage / "work")
            override_arg = str(override_host.resolve())
            store_path = store_dir_path(eff_cache_dir).resolve()
            store_path.mkdir(parents=True, exist_ok=True)
            store_arg = str(store_path)

        profiles: list[tuple[RegionNode, str, str]] = []
        for idx, (node, pbf_path) in enumerate(zip(targets, pbf_paths), start=1):
            if cancel_event.is_set():
                raise CancelledError("build cancelled")
            iso2 = (node.iso2 or "").upper()
            pbf_arg = win_to_wsl_path(pbf_path.resolve()) if mode == "wsl" else str(pbf_path.resolve())
            if mode == "wsl":
                l_dir = f"{wsl_stage}/local_{idx}"
                _stream_subprocess(
                    ["wsl", "--", "bash", "-lc", f"mkdir -p '{l_dir}'"],
                    _emit,
                    cancel_event,
                    proc_holder,
                )
            else:
                l_dir_p = native_stage / f"local_{idx}"
                l_dir_p.mkdir(parents=True, exist_ok=True)
                l_dir = str(l_dir_p)

            _emit(f"[{idx}/{len(targets)}] Generating profile for {node.name} ({iso2})...")
            init_args = [
                "init",
                "--card", base_arg,
                "--country", iso2,
                "--osm", pbf_arg,
                "--out", build_out,
                "--local-dir", l_dir,
                "--yes",
                "--no-doctor",
            ]
            _run_o2c_init(init_args)
            if mode == "wsl":
                pr = subprocess.run(
                    ["wsl", "--", "bash", "-lc", f"ls '{l_dir}'/*.profile.toml 2>/dev/null | head -n 1"],
                    capture_output=True,
                    text=True,
                    check=False,
                    **_win_no_window_kwargs(),
                )
                profile_arg = pr.stdout.strip() or f"{l_dir}/{iso2.lower()}.profile.toml"
            else:
                profile_arg = str(_find_generated_profile(Path(l_dir), iso2))
            profiles.append((node, profile_arg, pbf_arg))

        if use_recipe:
            entries = [
                {"profile": prof, "osm": pbf_arg, "local": override_arg}
                for _node, prof, pbf_arg in profiles
            ]
            recipe_host = native_stage / "recipe.toml"
            recipe_host.write_text(
                generate_recipe_toml(base_arg, store_arg, entries),
                encoding="utf-8",
                newline="\n",
            )
            recipe_arg = win_to_wsl_path(recipe_host.resolve()) if mode == "wsl" else str(recipe_host.resolve())
            _emit(f"Building {len(profiles)} country(ies) via build.py --recipe...")
            _run_o2c([
                "--recipe", recipe_arg,
                "--out", build_out,
                "--work", work_arg,
                "--replace",
                "--no-doctor",
            ])
        else:
            node, prof, pbf_arg = profiles[0]
            _emit(f"Building {node.name} via build.py --profile...")
            _run_o2c([
                "--profile", prof,
                "--base", base_arg,
                "--out", build_out,
                "--osm", pbf_arg,
                "--local", override_arg,
                "--work", work_arg,
                "--replace",
                "--no-doctor",
            ])

        if mode == "wsl":
            _emit(f"Copying built image to {out_img.name}...")
            _stream_subprocess(
                ["wsl", "--", "bash", "-lc", f"cp '{build_out}' '{win_to_wsl_path(out_img.resolve())}'"],
                _emit,
                cancel_event,
                proc_holder,
            )

        out_size = out_img.stat().st_size
        _emit(f"Done — wrote {out_img.name} ({_fmt_bytes(out_size)})")
        return {
            "output_path": str(out_img),
            "output_bytes": out_size,
            "series": series,
            "countries": [n.iso2 for n in targets],
            "used_recipe": use_recipe,
        }
    finally:
        shutil.rmtree(native_stage, ignore_errors=True)
        if mode == "wsl":
            subprocess.run(
                ["wsl", "--", "rm", "-rf", wsl_stage],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                **_win_no_window_kwargs(),
            )


# ---------------------------------------------------------------------------
# PySide6 (Qt 6) Desktop GUI
# ---------------------------------------------------------------------------

def _qt_amp(text: str) -> str:
    return text.replace("&", "&&")


def _build_qt_stylesheet(*, dark: bool) -> str:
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
    QLabel#subtitleLabel, QLabel#hintLabel, QLabel#summaryLabel {{
        color: {muted};
        font-weight: 400;
    }}
    QLabel#badgeOk {{
        color: {"#7ae09d" if dark else "#146c32"};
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
    QCheckBox:disabled {{
        color: {muted};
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
    """


def _monospace_font_name() -> str:
    if os.name == "nt":
        return "Consolas"
    if sys.platform == "darwin":
        return "Menlo"
    return "Monospace"


def _run_gui(*, smoke_test: bool = False) -> int:
    from PySide6 import QtCore, QtGui, QtWidgets
    from PySide6.QtCore import Qt, Signal

    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "osm2clarion.MapBuilder.1"
            )
        except Exception:
            pass

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("osm2clarion")
    app.setApplicationVersion(APP_VERSION)
    app.setOrganizationName("osm2clarion")

    is_dark = app.palette().color(QtGui.QPalette.ColorRole.Window).lightness() < 128
    app.setStyleSheet(_build_qt_stylesheet(dark=is_dark))

    ico_path = resource_path("assets", "osm2clarion.ico")
    png_path = resource_path("assets", "osm2clarion.png")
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
        build_done = Signal(str, str, str)

    class MapBuilderWindow(QtWidgets.QMainWindow):
        def __init__(self) -> None:
            super().__init__()
            self.cache_dir = default_cache_dir()
            self.settings = load_settings(self.cache_dir)
            self.lang: str = self.settings["language"]

            self.setWindowTitle(self._t("win_title"))
            if not app_icon.isNull():
                self.setWindowIcon(app_icon)
            self.setMinimumSize(740, 600)
            self._apply_initial_geometry()

            self.catalog = build_fallback_catalog()
            self.selection = SelectionState(self.catalog)
            self.ref_info: dict | None = None
            self.busy = False
            self.cancel_event = threading.Event()
            self.proc_holder: list = []
            self.last_output_path: Path | None = None
            self._job_start_time: float | None = None
            self._last_log_was_dl_pct = False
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
            self.bridge.build_done.connect(self._apply_build_done)

            self._elapsed_timer = QtCore.QTimer(self)
            self._elapsed_timer.setInterval(1000)
            self._elapsed_timer.timeout.connect(self._tick_elapsed)

            self._build_ui()
            self._apply_settings_to_widgets()
            self._apply_series_controls("QY8")
            self._populate_tree()
            self._apply_cache_label()
            self._update_selection_summary()

            if not smoke_test:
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
            geom = str(self.settings.get("window_geometry") or "920x720")
            m = re.match(r"^(\d+)x(\d+)", geom.strip())
            if m:
                gw = max(740, min(int(m.group(1)), avail.width() - 32))
                gh = max(600, min(int(m.group(2)), avail.height() - 48))
            else:
                gw = min(920, avail.width() - 32)
                gh = min(720, avail.height() - 48)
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
                "opt_cameras": bool(self.chk_cameras.isChecked()),
                "opt_map_icons": bool(self.chk_map_icons.isChecked()),
                "opt_point": bool(self.chk_point.isChecked()),
                "opt_ev": bool(self.chk_ev.isChecked()),
                "opt_frway": bool(self.chk_frway.isChecked()),
                "opt_use_store": bool(self.chk_use_store.isChecked()),
                "cws_url": self.cws_url_edit.text().strip(),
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

            # Header
            header = QtWidgets.QHBoxLayout()
            header.setSpacing(10)
            if not logo_pixmap.isNull():
                logo_lbl = QtWidgets.QLabel()
                logo_lbl.setPixmap(
                    logo_pixmap.scaled(
                        40, 40,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                logo_lbl.setFixedSize(42, 42)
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

            self.lang_combo = QtWidgets.QComboBox()
            self.lang_combo.addItems(["EN", "PT"])
            self.lang_combo.setCurrentText(self.lang.upper())
            self.lang_combo.currentTextChanged.connect(self._on_lang_change)
            header.addWidget(self.lang_combo)

            self.eula_btn = QtWidgets.QPushButton(self._t("btn_eula"))
            self.eula_btn.clicked.connect(self._show_eula_dialog)
            header.addWidget(self.eula_btn)

            self.about_btn = QtWidgets.QPushButton(self._t("btn_about"))
            self.about_btn.clicked.connect(self._show_about_dialog)
            header.addWidget(self.about_btn)
            outer.addLayout(header)

            # 1. Base SD Card Image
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
            self.ref_edit.setPlaceholderText("my-card.img")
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

            # Splitter between Country Selection and Options+Progress
            self.splitter = QtWidgets.QSplitter(Qt.Orientation.Vertical)
            self.splitter.setChildrenCollapsible(False)

            # 2. Country Selection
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
            map_lay.addLayout(filter_row)

            self.tree = QtWidgets.QTreeWidget()
            self.tree.setHeaderHidden(True)
            self.tree.setRootIsDecorated(False)
            self.tree.setUniformRowHeights(True)
            self.tree.setAlternatingRowColors(True)
            self.tree.setMinimumHeight(100)
            self.tree.itemChanged.connect(self._on_tree_item_changed)
            map_lay.addWidget(self.tree, 1)

            self.sel_summary_lbl = QtWidgets.QLabel(self._t("sel_none"))
            self.sel_summary_lbl.setObjectName("summaryLabel")
            self.sel_summary_lbl.setWordWrap(True)
            map_lay.addWidget(self.sel_summary_lbl)
            self.splitter.addWidget(self.map_group)

            # Bottom pane: Options + Progress
            lower_pane = QtWidgets.QWidget()
            lower_lay = QtWidgets.QVBoxLayout(lower_pane)
            lower_lay.setContentsMargins(0, 0, 0, 0)
            lower_lay.setSpacing(6)

            # 3. Build Options
            self.opts_group = QtWidgets.QGroupBox(_qt_amp(self._t("frame_opts")))
            self.opts_group.setSizePolicy(
                QtWidgets.QSizePolicy.Policy.Preferred, QtWidgets.QSizePolicy.Policy.Fixed
            )
            opts_lay = QtWidgets.QVBoxLayout(self.opts_group)
            opts_lay.setSpacing(5)

            checks_grid = QtWidgets.QGridLayout()
            checks_grid.setHorizontalSpacing(14)
            checks_grid.setVerticalSpacing(4)
            self.chk_cameras = QtWidgets.QCheckBox(_qt_amp(self._t("opt_cameras")))
            self.chk_map_icons = QtWidgets.QCheckBox(_qt_amp(self._t("opt_map_icons")))
            self.chk_point = QtWidgets.QCheckBox(_qt_amp(self._t("opt_point")))
            self.chk_ev = QtWidgets.QCheckBox(_qt_amp(self._t("opt_ev")))
            self.chk_frway = QtWidgets.QCheckBox(_qt_amp(self._t("opt_frway")))
            checks_grid.addWidget(self.chk_cameras, 0, 0)
            checks_grid.addWidget(self.chk_map_icons, 0, 1)
            checks_grid.addWidget(self.chk_point, 1, 0)
            checks_grid.addWidget(self.chk_ev, 1, 1)
            checks_grid.addWidget(self.chk_frway, 1, 2)
            checks_grid.setColumnStretch(3, 1)
            opts_lay.addLayout(checks_grid)

            self.qy7_hint_lbl = QtWidgets.QLabel(self._t("lbl_qy7_hint"))
            self.qy7_hint_lbl.setObjectName("hintLabel")
            self.qy7_hint_lbl.setWordWrap(True)
            opts_lay.addWidget(self.qy7_hint_lbl)

            cws_row = QtWidgets.QHBoxLayout()
            cws_row.setSpacing(8)
            self.lbl_cws_url = QtWidgets.QLabel(self._t("lbl_cws_url"))
            cws_row.addWidget(self.lbl_cws_url)
            self.cws_url_edit = QtWidgets.QLineEdit()
            self.cws_url_edit.setPlaceholderText(self._t("cws_placeholder"))
            self.cws_url_edit.setClearButtonEnabled(True)
            cws_row.addWidget(self.cws_url_edit, 1)
            opts_lay.addLayout(cws_row)

            store_row = QtWidgets.QHBoxLayout()
            store_row.setSpacing(8)
            self.chk_use_store = QtWidgets.QCheckBox(_qt_amp(self._t("opt_use_store")))
            store_row.addWidget(self.chk_use_store)
            store_row.addStretch(1)
            self.cache_lbl = QtWidgets.QLabel(self._t("cache_empty"))
            self.cache_lbl.setObjectName("hintLabel")
            store_row.addWidget(self.cache_lbl)
            self.clear_cache_btn = QtWidgets.QPushButton(_qt_amp(self._t("btn_clear_cache")))
            self.clear_cache_btn.clicked.connect(self._on_clear_cache)
            store_row.addWidget(self.clear_cache_btn)
            opts_lay.addLayout(store_row)

            lower_lay.addWidget(self.opts_group)

            # 4. Progress & Build Log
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
            self.log_text.setMinimumHeight(70)
            log_font = QtGui.QFont(_monospace_font_name(), 9)
            log_font.setStyleHint(QtGui.QFont.StyleHint.Monospace)
            self.log_text.setFont(log_font)
            prog_lay.addWidget(self.log_text, 1)

            self.opts_group.setMinimumHeight(self.opts_group.sizeHint().height())
            lower_lay.addWidget(self.prog_group, 1)
            self.splitter.addWidget(lower_pane)
            self.splitter.setStretchFactor(0, 3)
            self.splitter.setStretchFactor(1, 2)
            outer.addWidget(self.splitter, 1)

            # Bottom action bar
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

            self.build_btn = QtWidgets.QPushButton(self._t("btn_build"))
            self.build_btn.setObjectName("primaryButton")
            self.build_btn.setMinimumWidth(132)
            self.build_btn.clicked.connect(self._on_build)
            bottom.addWidget(self.build_btn)
            outer.addLayout(bottom)

            for chk in (
                self.chk_cameras,
                self.chk_map_icons,
                self.chk_point,
                self.chk_ev,
                self.chk_frway,
                self.chk_use_store,
            ):
                chk.toggled.connect(self._on_option_changed)
            self.cws_url_edit.editingFinished.connect(self._on_option_changed)

        def _apply_settings_to_widgets(self) -> None:
            for chk, key in (
                (self.chk_cameras, "opt_cameras"),
                (self.chk_map_icons, "opt_map_icons"),
                (self.chk_point, "opt_point"),
                (self.chk_ev, "opt_ev"),
                (self.chk_frway, "opt_frway"),
                (self.chk_use_store, "opt_use_store"),
            ):
                chk.blockSignals(True)
                chk.setChecked(bool(self.settings.get(key, False)))
                chk.blockSignals(False)
            self.cws_url_edit.blockSignals(True)
            self.cws_url_edit.setText(str(self.settings.get("cws_url", "")))
            self.cws_url_edit.blockSignals(False)

        def _apply_language(self) -> None:
            self.setWindowTitle(self._t("win_title"))
            self.subtitle_lbl.setText(self._t("subtitle", ver=APP_VERSION))
            self.eula_btn.setText(self._t("btn_eula"))
            self.about_btn.setText(self._t("btn_about"))
            self.ref_group.setTitle(_qt_amp(self._t("frame_ref")))
            self.ref_path_lbl.setText(self._t("lbl_img_path"))
            self.browse_btn.setText(_qt_amp(self._t("btn_browse")))
            self.map_group.setTitle(_qt_amp(self._t("frame_map")))
            self.sel_map_lbl.setText(self._t("lbl_select_map"))
            self.filter_edit.setPlaceholderText(self._t("filter_placeholder"))
            self.clear_sel_btn.setText(_qt_amp(self._t("btn_clear_sel")))
            self.opts_group.setTitle(_qt_amp(self._t("frame_opts")))
            self.chk_cameras.setText(_qt_amp(self._t("opt_cameras")))
            self.chk_map_icons.setText(_qt_amp(self._t("opt_map_icons")))
            self.chk_point.setText(_qt_amp(self._t("opt_point")))
            self.chk_ev.setText(_qt_amp(self._t("opt_ev")))
            self.chk_frway.setText(_qt_amp(self._t("opt_frway")))
            self.qy7_hint_lbl.setText(self._t("lbl_qy7_hint"))
            self.lbl_cws_url.setText(self._t("lbl_cws_url"))
            self.cws_url_edit.setPlaceholderText(self._t("cws_placeholder"))
            self.chk_use_store.setText(_qt_amp(self._t("opt_use_store")))
            self.clear_cache_btn.setText(_qt_amp(self._t("btn_clear_cache")))
            self.prog_group.setTitle(_qt_amp(self._t("frame_prog")))
            self.open_out_btn.setText(_qt_amp(self._t("btn_open_out")))
            self.cancel_btn.setText(_qt_amp(self._t("btn_cancel")))
            self.download_btn.setText(_qt_amp(self._t("btn_download")))
            self.build_btn.setText(_qt_amp(self._t("btn_build")))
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
            self._persist_settings()

        def _apply_series_controls(self, series: str) -> None:
            is_qy7 = (series or "QY8").upper() == "QY7"
            for chk in (self.chk_point, self.chk_ev, self.chk_frway):
                chk.setEnabled(is_qy7)
                chk.setToolTip("" if is_qy7 else self._t("lbl_qy7_hint"))
            self.qy7_hint_lbl.setVisible(not is_qy7)

        def _show_eula_dialog(self, *, require_accept: bool = False) -> bool:
            dlg = QtWidgets.QDialog(self)
            dlg.setWindowTitle(self._t("eula_title"))
            dlg.resize(640, 440)
            dlg.setMinimumSize(460, 340)
            lay = QtWidgets.QVBoxLayout(dlg)
            lay.setContentsMargins(14, 14, 14, 14)
            lay.setSpacing(10)

            txt = QtWidgets.QPlainTextEdit()
            txt.setObjectName("logBox")
            txt.setReadOnly(True)
            txt.setPlainText(load_eula_text())
            lf = QtGui.QFont(_monospace_font_name(), 9)
            lf.setStyleHint(QtGui.QFont.StyleHint.Monospace)
            txt.setFont(lf)
            lay.addWidget(txt, 1)

            if not require_accept:
                btns = QtWidgets.QHBoxLayout()
                btns.addStretch(1)
                close_btn = QtWidgets.QPushButton(self._t("eula_close"))
                close_btn.clicked.connect(dlg.accept)
                btns.addWidget(close_btn)
                lay.addLayout(btns)
                dlg.exec()
                return True

            accept_chk = QtWidgets.QCheckBox(_qt_amp(self._t("eula_check")))
            lay.addWidget(accept_chk)
            btns = QtWidgets.QHBoxLayout()
            btns.addStretch(1)
            decline_btn = QtWidgets.QPushButton(self._t("eula_decline"))
            accept_btn = QtWidgets.QPushButton(self._t("eula_accept"))
            accept_btn.setObjectName("primaryButton")
            accept_btn.setEnabled(False)
            accept_chk.toggled.connect(accept_btn.setEnabled)
            decline_btn.clicked.connect(dlg.reject)
            accept_btn.clicked.connect(dlg.accept)
            btns.addWidget(decline_btn)
            btns.addWidget(accept_btn)
            lay.addLayout(btns)
            if dlg.exec() == QtWidgets.QDialog.DialogCode.Accepted:
                self.settings["eula_accepted_version"] = EULA_VERSION
                self._persist_settings()
                return True
            return False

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
                    logo_pixmap.scaled(
                        84, 84,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lay.addWidget(ic)
            body = QtWidgets.QLabel(self._t("about_body", ver=APP_VERSION))
            body.setAlignment(Qt.AlignmentFlag.AlignCenter)
            body.setWordWrap(True)
            lay.addWidget(body)
            close_btn = QtWidgets.QPushButton(self._t("eula_close"))
            close_btn.clicked.connect(dlg.accept)
            row = QtWidgets.QHBoxLayout()
            row.addStretch(1)
            row.addWidget(close_btn)
            row.addStretch(1)
            lay.addLayout(row)
            dlg.exec()

        def _append_log(self, text: str) -> None:
            is_dl_pct = bool(re.match(r"^\[\d+/\d+\] Downloading .+: \d+\.\d+%", text))
            if is_dl_pct and self._last_log_was_dl_pct:
                cursor = self.log_text.textCursor()
                cursor.movePosition(QtGui.QTextCursor.MoveOperation.End)
                cursor.movePosition(
                    QtGui.QTextCursor.MoveOperation.StartOfBlock,
                    QtGui.QTextCursor.MoveMode.KeepAnchor,
                )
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
            self.build_btn.setEnabled(enabled)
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

        def _apply_ref_ok(self, info: dict) -> None:
            series = info["series"]
            parts = [p for p in (info.get("app"), info.get("market"), info.get("db_code")) if p]
            details = " · ".join(parts) if parts else f"{series} SD"
            self._apply_series_controls(series)
            self.ref_badge_lbl.setText(
                self._t(
                    "ref_ok",
                    series=series,
                    details=details,
                    tiles=int(info.get("tile_count", 0)),
                    size=_fmt_bytes(info["size_bytes"]),
                )
            )
            self.ref_badge_lbl.setObjectName("badgeOk")
            self.ref_badge_lbl.style().unpolish(self.ref_badge_lbl)
            self.ref_badge_lbl.style().polish(self.ref_badge_lbl)

        def _apply_ref_err(self, err_s: str) -> None:
            self.ref_badge_lbl.setText(self._t("ref_invalid", err=err_s))
            self.ref_badge_lbl.setObjectName("badgeInvalid")
            self.ref_badge_lbl.style().unpolish(self.ref_badge_lbl)
            self.ref_badge_lbl.style().polish(self.ref_badge_lbl)

        def _apply_cache_label(self) -> None:
            countries, cells, sz = store_cache_stats(self.cache_dir)
            if countries == 0 and cells == 0 and sz == 0:
                self.cache_lbl.setText(self._t("cache_empty"))
            else:
                self.cache_lbl.setText(
                    self._t("cache_info", countries=countries, cells=cells, size=_fmt_bytes(sz))
                )

        def _on_clear_cache(self) -> None:
            if self.busy:
                return
            countries, cells, sz = store_cache_stats(self.cache_dir)
            if countries == 0 and cells == 0 and sz == 0:
                QtWidgets.QMessageBox.information(
                    self, self._t("dlg_cache_empty_title"), self._t("dlg_cache_empty_body")
                )
                return
            ans = QtWidgets.QMessageBox.question(
                self,
                self._t("dlg_cache_clear_title"),
                self._t("dlg_cache_clear_body", countries=countries, cells=cells, size=_fmt_bytes(sz)),
            )
            if ans != QtWidgets.QMessageBox.StandardButton.Yes:
                return
            freed = clear_store_cache(self.cache_dir)
            self._apply_cache_label()
            self._apply_status(self._t("status_cache_cleared", size=_fmt_bytes(freed)))

        def _on_open_output(self) -> None:
            if self.last_output_path is not None:
                try:
                    reveal_in_file_manager(self.last_output_path)
                except Exception as exc:
                    QtWidgets.QMessageBox.critical(self, self._t("dlg_open_err"), str(exc))

        def _current_options(self) -> BuildOptions:
            return BuildOptions(
                cameras=bool(self.chk_cameras.isChecked()),
                map_icons=bool(self.chk_map_icons.isChecked()),
                point=bool(self.chk_point.isChecked()),
                ev=bool(self.chk_ev.isChecked()),
                frway=bool(self.chk_frway.isChecked()),
                cws_url=self.cws_url_edit.text().strip(),
                use_store=bool(self.chk_use_store.isChecked()),
            )

        def _update_selection_summary(self) -> None:
            targets = self.selection.selected_nodes()
            if not targets:
                self.sel_summary_lbl.setText(self._t("sel_none"))
                return
            cached = sum(
                1
                for n in targets
                if (p := pbf_cache_path(self.cache_dir, n)).is_file() and p.stat().st_size > 0
            )
            missing = len(targets) - cached
            names = ", ".join(n.name for n in targets[:4])
            if len(targets) > 4:
                names += f" (+{len(targets) - 4})"
            self.sel_summary_lbl.setText(
                self._t("sel_summary", names=names, cached=cached, missing=missing)
            )

        def _on_filter_change(self, _text: str) -> None:
            self._populate_tree()

        def _on_clear_selection(self) -> None:
            if self.busy:
                return
            self.selection.clear()
            self._sync_tree_check_states()
            self._update_selection_summary()

        def _populate_tree(self) -> None:
            self._populating_tree = True
            self.tree.blockSignals(True)
            try:
                self.tree.clear()
                self._tree_items.clear()
                for nid in self.selection.filter_visible(self.filter_edit.text()):
                    node = self.catalog.nodes[nid]
                    label = f"{node.name} ({node.iso2})"
                    item = QtWidgets.QTreeWidgetItem(self.tree, [label])
                    item.setData(0, Qt.ItemDataRole.UserRole, nid)
                    item.setFlags(
                        item.flags()
                        | Qt.ItemFlag.ItemIsUserCheckable
                        | Qt.ItemFlag.ItemIsEnabled
                        | Qt.ItemFlag.ItemIsSelectable
                    )
                    item.setCheckState(
                        0,
                        Qt.CheckState.Checked
                        if self.selection.is_checked(nid)
                        else Qt.CheckState.Unchecked,
                    )
                    self._tree_items[nid] = item
            finally:
                self.tree.blockSignals(False)
                self._populating_tree = False

        def _sync_tree_check_states(self) -> None:
            self._populating_tree = True
            self.tree.blockSignals(True)
            try:
                for nid, item in self._tree_items.items():
                    item.setCheckState(
                        0,
                        Qt.CheckState.Checked
                        if self.selection.is_checked(nid)
                        else Qt.CheckState.Unchecked,
                    )
            finally:
                self.tree.blockSignals(False)
                self._populating_tree = False

        def _on_tree_item_changed(self, item: QtWidgets.QTreeWidgetItem, col: int) -> None:
            if self._populating_tree or col != 0:
                return
            nid = item.data(0, Qt.ItemDataRole.UserRole)
            if not nid:
                return
            self.selection.set_checked(nid, item.checkState(0) == Qt.CheckState.Checked)
            self._update_selection_summary()

        def _apply_catalog(self, cat: object) -> None:
            assert isinstance(cat, RegionCatalog)
            prev_selected = {n.id for n in self.selection.selected_nodes()}
            self.catalog = cat
            self.selection = SelectionState(cat)
            for nid in prev_selected:
                self.selection.set_checked(nid, True)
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
                    self.bridge.ref_ok.emit(info)
                    self.bridge.status.emit(
                        self._t("status_ready_ref", series=info["series"], size=_fmt_bytes(info["size_bytes"]))
                    )
                    if info["series"] == "QY8":
                        self.bridge.status.emit(self._t("status_qy8_note"))
                except Exception as exc:
                    self.ref_info = None
                    err_s = str(exc)
                    self.bridge.ref_err.emit(err_s)
                    self.bridge.status.emit(self._t("ref_invalid", err=err_s))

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
            targets = self.selection.selected_nodes()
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
                        self.bridge.status.emit,
                        self.cancel_event,
                        on_percent=self.bridge.progress.emit,
                    )
                    self.bridge.progress.emit(100.0)
                    self.bridge.status.emit(self._t("status_dl_done", cnt=len(targets)))
                except CancelledError:
                    self.bridge.status.emit(self._t("status_dl_cancel"))
                except Exception as exc:
                    self.bridge.status.emit(self._t("status_dl_err", err=exc))
                finally:
                    self.bridge.update_summary.emit()
                    self.bridge.busy.emit(False)

            threading.Thread(target=worker, daemon=True).start()

        def _apply_build_done(self, path_s: str, size_s: str, elapsed_s: str) -> None:
            self.open_out_btn.setEnabled(True)
            ans = QtWidgets.QMessageBox.question(
                self,
                self._t("dlg_done_title"),
                self._t("dlg_done_body", path=path_s, size=size_s, elapsed=elapsed_s),
            )
            if ans == QtWidgets.QMessageBox.StandardButton.Yes:
                self._on_open_output()

        def _on_build(self) -> None:
            if self.busy:
                return
            ref_str = self.ref_edit.text().strip()
            if not ref_str:
                QtWidgets.QMessageBox.information(
                    self, self._t("dlg_no_ref_title"), self._t("dlg_no_ref_body")
                )
                return
            ref_img = Path(ref_str)
            try:
                ref_info = self.ref_info or inspect_reference_image(ref_img)
                self.ref_info = ref_info
            except Exception as exc:
                QtWidgets.QMessageBox.critical(
                    self, self._t("dlg_no_ref_title"), str(exc)
                )
                return
            targets = self.selection.selected_nodes()
            if not targets:
                QtWidgets.QMessageBox.information(
                    self, self._t("dlg_no_map_title"), self._t("dlg_no_map_body")
                )
                return
            options = self._current_options()
            try:
                options.validate()
            except ValueError as exc:
                QtWidgets.QMessageBox.critical(self, self._t("win_title"), str(exc))
                return

            missing = [
                n
                for n in targets
                if not (
                    (p := pbf_cache_path(self.cache_dir, n)).is_file() and p.stat().st_size > 0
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
            default_out = str(
                Path(init_out_dir) / suggest_output_filename(targets, series=ref_info["series"])
            )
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

            need_gb = min_free_gb_for(ref_info)
            try:
                space_ok, out_free, tmp_free = check_free_space(out_img.parent, min_gb=need_gb)
                if not space_ok:
                    ans = QtWidgets.QMessageBox.question(
                        self,
                        self._t("dlg_space_title"),
                        self._t(
                            "dlg_space_body",
                            need=need_gb,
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
            self.cancel_event.clear()
            self._apply_progress(0.0)
            self._apply_busy(True)

            def worker() -> None:
                started = time.monotonic()
                try:
                    pbf_paths = download_pbfs(
                        targets,
                        self.cache_dir,
                        self.bridge.status.emit,
                        self.cancel_event,
                        on_percent=self.bridge.progress.emit,
                    )
                    self.bridge.progress.emit(0.0)
                    res = run_build_pipeline(
                        ref_img,
                        out_img,
                        targets,
                        pbf_paths,
                        self.bridge.status.emit,
                        self.cancel_event,
                        self.proc_holder,
                        options=options,
                        on_percent=self.bridge.progress.emit,
                        cache_dir=self.cache_dir,
                    )
                    self.bridge.progress.emit(100.0)
                    self.last_output_path = out_img
                    elapsed_s = _fmt_elapsed(time.monotonic() - started)
                    self.bridge.build_done.emit(
                        str(out_img), _fmt_bytes(res["output_bytes"]), elapsed_s
                    )
                except CancelledError:
                    self.bridge.status.emit(self._t("status_build_cancel"))
                except Exception as exc:
                    self.bridge.status.emit(self._t("status_build_err", err=exc))
                finally:
                    self.bridge.refresh_cache.emit()
                    self.bridge.update_summary.emit()
                    self.bridge.busy.emit(False)

            threading.Thread(target=worker, daemon=True).start()

        def _on_cancel(self) -> None:
            if not self.busy:
                return
            self.cancel_event.set()
            if self.proc_holder:
                try:
                    self.proc_holder[0].terminate()
                except Exception:
                    pass
            self._apply_status(self._t("status_cancelling"))

        def closeEvent(self, event: QtGui.QCloseEvent) -> None:  # noqa: N802
            if self.busy:
                self.cancel_event.set()
                if self.proc_holder:
                    try:
                        self.proc_holder[0].terminate()
                    except Exception:
                        pass
            self._persist_settings()
            super().closeEvent(event)

    win = MapBuilderWindow()
    if smoke_test:
        win.show()
        app.processEvents()
        win._apply_series_controls("QY7")
        assert win.chk_point.isEnabled() and win.chk_ev.isEnabled() and win.chk_frway.isEnabled()
        win._apply_series_controls("QY8")
        assert not win.chk_point.isEnabled() and not win.chk_ev.isEnabled() and not win.chk_frway.isEnabled()
        win.close()
        print("osm2clarion_gui smoke-ui: PASS")
        return 0

    if int(win.settings.get("eula_accepted_version", 0)) < EULA_VERSION:
        if not win._show_eula_dialog(require_accept=True):
            return 0
    win.show()
    return int(app.exec())


# ---------------------------------------------------------------------------
# Fast stdlib-only self-test
# ---------------------------------------------------------------------------

def run_selftest() -> int:
    passed = 0

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal passed
        if not cond:
            raise AssertionError(f"FAIL {name}: {detail}")
        passed += 1

    # 1. Supported country catalog & Geofabrik parsing.
    fb = build_fallback_catalog()
    check("fallback_nonempty", len(fb.roots) >= 35, str(len(fb.roots)))
    check("fallback_all_supported", all(n.iso2 in SUPPORTED_ISO2 for n in fb.all_nodes()))

    sample_idx = {
        "features": [
            {
                "properties": {
                    "id": "europe/portugal",
                    "name": "Portugal",
                    "iso3166-1:alpha2": ["PT"],
                    "urls": {"pbf": "https://download.geofabrik.de/europe/portugal-latest.osm.pbf"},
                }
            },
            {
                "properties": {
                    "id": "europe/portugal/norte",
                    "name": "Norte",
                    "parent": "europe/portugal",
                    "urls": {"pbf": "https://download.geofabrik.de/europe/portugal-latest.osm.pbf"},
                }
            },
            {
                "properties": {
                    "id": "south-america/brazil",
                    "name": "Brazil",
                    "iso3166-1:alpha2": ["BR"],
                    "urls": {"pbf": "https://download.geofabrik.de/south-america/brazil-latest.osm.pbf"},
                }
            },
        ]
    }
    cat = parse_geofabrik_index(sample_idx, supported_only=True)
    check("parse_filters_subregion_and_unsupported", list(cat.roots) == ["europe/portugal"], str(cat.roots))

    # 2. SelectionState.
    sel = SelectionState(cat)
    sel.toggle("europe/portugal")
    check("selection_toggle_on", len(sel.selected_nodes()) == 1)
    check("selection_filter_match", sel.filter_visible("port") == ["europe/portugal"])
    check("selection_filter_miss", sel.filter_visible("finland") == [])
    sel.clear()
    check("selection_clear", sel.selected_nodes() == [])

    # 3. TOML writers (area mode keys only).
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        opts = BuildOptions(cameras=True, map_icons=False, point=True, ev=True, frway=False, cws_url="https://example.invalid/cws")
        qy8_toml = write_local_override_toml(tdp / "qy8.toml", "QY8", opts).read_text(encoding="utf-8")
        check("qy8_toml_has_cameras_and_cws", "cameras = true" in qy8_toml and 'cws_url = "https://example.invalid/cws"' in qy8_toml, qy8_toml)
        check("qy8_toml_omits_qy7_search", "point =" not in qy8_toml and "ev =" not in qy8_toml and "frway =" not in qy8_toml, qy8_toml)
        qy7_toml = write_local_override_toml(tdp / "qy7.toml", "QY7", opts).read_text(encoding="utf-8")
        check("qy7_toml_has_search", "point = true" in qy7_toml and "ev = true" in qy7_toml and "frway = false" in qy7_toml, qy7_toml)

        rec = generate_recipe_toml("/base.img", "/store", [{"profile": "/p.toml", "osm": "/p.pbf", "local": "/o.toml"}])
        check("recipe_toml_fields", 'base = "/base.img"' in rec and "[[country]]" in rec and 'local = "/o.toml"' in rec, rec)

        # Settings round-trip.
        save_settings(tdp, {**_default_settings(), "language": "pt", "opt_cameras": True})
        loaded = load_settings(tdp)
        check("settings_roundtrip", loaded["language"] == "pt" and loaded["opt_cameras"] is True, repr(loaded))

        # Store cache stats & clear.
        (tdp / "store" / "countries" / "620").mkdir(parents=True)
        (tdp / "store" / "cells" / "B38R001R").mkdir(parents=True)
        (tdp / "store" / "cells" / "B38R001R" / "data.bin").write_bytes(b"x" * 128)
        cc, cells_n, sz = store_cache_stats(tdp)
        check("store_stats", (cc, cells_n, sz) == (1, 1, 128), str((cc, cells_n, sz)))
        freed = clear_store_cache(tdp)
        check("store_clear", freed == 128 and store_cache_stats(tdp) == (0, 0, 0))

    # 4. Path & progress helpers.
    check("win_to_wsl", win_to_wsl_path(Path(r"C:\Users\test\card.img")) == "/mnt/c/Users/test/card.img")
    check("allow_neighbour_extract", extract_allow_neighbour_arg(["retry with --allow-neighbour ES,FR"]) == "ES,FR")
    check("suggest_name_qy7", suggest_output_filename([cat.nodes["europe/portugal"]], "QY7") == "qy7_portugal.img")
    check("progress_roads", estimate_pipeline_progress("===== roads", 1, 1) == 35.0)

    print(f"osm2clarion_gui selftest: {passed}/{passed} PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="osm2clarion desktop GUI (Clarion QY7 & QY8)")
    ap.add_argument("--selftest", action="store_true", help="Run stdlib-only self-tests")
    ap.add_argument("--smoke-ui", action="store_true", help="Instantiate the Qt window headlessly and exit")
    args = ap.parse_args(argv)
    if args.selftest:
        return run_selftest()
    return _run_gui(smoke_test=args.smoke_ui)


if __name__ == "__main__":
    raise SystemExit(main())
