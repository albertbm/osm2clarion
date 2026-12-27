// SPDX-License-Identifier: GPL-3.0-or-later
//! Multi-core Clarion QY8 (X08-03-00) level-0 building map (`HOUSE001/B*.DAT`) builder.
//!
//! Matches `osm2clarion/tools/house_encode.py`, `bg_encode.py`, `tile_header.py`,
//! and `clarion_format.X08_03` container, header, zlib window (`wbits=13`, `0x58 0x85`),
//! and parcel record formats.

use crate::clarion::{
    addr, pad_align, put_u16be, put_u32be, zlib_compress_w13, zlib_compress_w15_pad4, ALIGN,
    Boundary,
};
use anyhow::{bail, Context, Result};
use clap::ValueEnum;
use geo::{Area, BooleanOps, Coord, InteriorPoint, LineString, MultiPolygon, Polygon, Rect, Simplify};
use osmpbf::{Element, ElementReader};
use rayon::prelude::*;
use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs;
use std::path::Path;

pub const UNITS: i32 = 2048;
pub const GRID: usize = 16;
pub const AREA_KIND: u16 = 0x80;
pub const HDR_WORDS: usize = 24;
pub const TABLE_PAIRS: usize = 12;
pub const TABLE_OFF: usize = 0x1000;
pub const DIR_OFF: usize = 0x1100;
pub const MAX_VERTS: usize = 600;
pub const MAX_SUBGROUP_SHAPES: usize = 0xFFF;

const BLD_LAYER: usize = 6;
const BLD_CLASS: u16 = 0x4064;
const FOREST_LAYER: usize = 1;
const FOREST_CLASS: u16 = 0x408C;
const PARK_LAYER: usize = 1;
const PARK_CLASS: u16 = 0x40D9;
const WATER_LAYER: usize = 2;
const WATER_CLASS: u16 = 0x4060;
const ROAD_LAYER: usize = 4;
const ROAD_CLASS: u16 = 0x40C7;

#[derive(Copy, Clone, Debug, Eq, PartialEq, ValueEnum)]
pub enum HouseMode {
    Off,
    Cities,
    Full,
}

#[derive(Copy, Clone, Debug, Eq, PartialEq, ValueEnum, Default)]
pub enum ClarionFormat {
    #[default]
    #[value(name = "x08-03")]
    X0803,
    #[value(name = "x08-02")]
    X0802,
}

#[derive(Clone, Debug)]
pub struct TemplateHeader {
    pub fmt: ClarionFormat,
    pub db_bounds: (i16, i16, i16, i16), // (lat_max, lat_min, lon_min, lon_max) arc-minutes
    pub data_version: String,
    pub source: Option<String>,
}

impl Default for TemplateHeader {
    fn default() -> Self {
        Self {
            fmt: ClarionFormat::X0803,
            db_bounds: (4800, 1280, -1200, 4080),
            data_version: "18/02/05/01".to_string(),
            source: None,
        }
    }
}

pub type Cell = (i32, i32, i32, i32); // (my, r, mx, c)

#[inline]
pub fn file_name(my: i32, r: i32, mx: i32, c: i32) -> String {
    format!("B{:02X}{:X}{:03X}{:X}.DAT", my, r, 1024 - mx, c)
}

#[inline]
pub fn cell_of(lon: f64, lat: f64) -> Cell {
    let y = lat * 1.5;
    let x = lon + 924.0;
    let my = y.floor() as i32;
    let mx = x.floor() as i32;
    let r = (((y - my as f64) * 8.0).floor() as i32).clamp(0, 7);
    let c = (((x - mx as f64) * 8.0).floor() as i32).clamp(0, 7);
    (my, r, mx, c)
}

#[inline]
pub fn cell_geo(my: i32, r: i32, mx: i32, c: i32) -> (f64, f64, f64, f64) {
    (
        mx as f64 - 924.0 + c as f64 / 8.0,
        (my as f64 + r as f64 / 8.0) / 1.5,
        1.0 / 8.0,
        1.0 / 12.0,
    )
}

#[inline]
pub fn parcel_code_l0(my: i32, r: i32, s: usize, mx: i32, c: i32, k: usize) -> (u16, u16) {
    let big_r = my >> 1;
    let big_c = mx >> 1;
    let si = s as i32;
    let ki = k as i32;
    let w0 = ((((big_c >> 8) << 7 | big_r) << 8)
        | ((my & 1) << 7)
        | (r << 4)
        | ((si & 3) << 2)
        | (si >> 2)) as u16;
    let w1 = (((big_c & 0xFF) << 8)
        | ((mx & 1) << 7)
        | (c << 4)
        | ((ki & 3) << 2)
        | (ki >> 2)) as u16;
    (w0, w1)
}

pub fn box_cells(lon0: f64, lat0: f64, lon1: f64, lat1: f64) -> Vec<Cell> {
    let (ya, ra, xa, ca) = cell_of(lon0, lat0);
    let (yb, rb, xb, cb) = cell_of(lon1 - 1e-9, lat1 - 1e-9);
    let mut out = Vec::new();
    for i in (ya * 8 + ra)..=(yb * 8 + rb) {
        for j in (xa * 8 + ca)..=(xb * 8 + cb) {
            out.push((i >> 3, i & 7, j >> 3, j & 7));
        }
    }
    out
}

fn decode_utf16be(bytes: &[u8]) -> String {
    let u16s: Vec<u16> = bytes
        .chunks_exact(2)
        .map(|c| u16::from_be_bytes([c[0], c[1]]))
        .collect();
    String::from_utf16_lossy(&u16s)
}

fn encode_utf16be(s: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(s.len() * 2);
    for u in s.encode_utf16() {
        out.extend_from_slice(&u.to_be_bytes());
    }
    out
}

fn i16be(d: &[u8], off: usize) -> i16 {
    i16::from_be_bytes([d[off], d[off + 1]])
}

pub fn read_template_header(path: &Path) -> Result<TemplateHeader> {
    let raw = fs::read(path).with_context(|| format!("reading template {:?}", path))?;
    if raw.len() < 0x1000 {
        bail!("template header too short: {} B", raw.len());
    }
    let db_bounds = (
        i16be(&raw, 0x184),
        i16be(&raw, 0x186),
        i16be(&raw, 0x188),
        i16be(&raw, 0x18A),
    );
    let dv_full = decode_utf16be(&raw[0xE0..0xE0 + 48]);
    let data_version = dv_full
        .strip_prefix("DATA VERSION ")
        .with_context(|| format!("unexpected DATA VERSION string: {:?}", dv_full))?
        .to_string();
    let src_bytes = &raw[0x3B0..0x3B0 + 22];
    let source = if src_bytes.iter().all(|&b| b == 0xFF) {
        None
    } else {
        Some(decode_utf16be(src_bytes))
    };
    let fmt_str = decode_utf16be(&raw[0xA0..0xA0 + 48]);
    let fmt = if fmt_str.contains("X08-02") {
        ClarionFormat::X0802
    } else {
        ClarionFormat::X0803
    };
    Ok(TemplateHeader {
        fmt,
        db_bounds,
        data_version,
        source,
    })
}

pub fn author_house_header(cell: Cell, hdr: &TemplateHeader) -> Result<[u8; 0x1000]> {
    let (my, r, mx, _c) = cell;
    let (lon0, _lat0, cw, _ch) = cell_geo(my, r, mx, cell.3);
    let mut h = [0xFFu8; 0x1000];
    let sect_slots: usize = match hdr.fmt {
        ClarionFormat::X0803 => 300,
        ClarionFormat::X0802 => 341,
    };
    match hdr.fmt {
        ClarionFormat::X0803 => {
            for &(a, b) in &[
                (0x4ACusize, 0x4EDusize),
                (0x52C, 0x5CC),
                (0x5D6, 0x800),
                (0x800 + 6 * sect_slots, 0x1000),
            ] {
                h[a..b].fill(0);
            }
            for &(off, txt) in &[
                (0x00usize, "CLARION"),
                (0x40, "ZENRIN"),
                (0x80, "CLA-NAVI06-01"),
                (0xA0, "FORMAT VERSION X08-03-00"),
                (0x162, "V06.00.00"),
            ] {
                let b = encode_utf16be(txt);
                h[off..off + b.len()].copy_from_slice(&b);
            }
            h[0x3AC..0x3AE].copy_from_slice(&[0x01, 0x00]);
            // house_encode.py overrides 0x4ed..0x4f4 to 00 ff*6
            h[0x4ED..0x4F4].copy_from_slice(&[0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF]);
        }
        ClarionFormat::X0802 => {
            for &(a, b) in &[
                (0x4ACusize, 0x5CCusize),
                (0x5D6, 0x800),
                (0x800 + 6 * sect_slots, 0x1000),
            ] {
                h[a..b].fill(0);
            }
            h[0x1AC..0x3AC].fill(0x00);
            for &(off, txt) in &[
                (0x00usize, "CLARION"),
                (0x40, "HITACHI"),
                (0x80, "CLA-NAVI05-01"),
                (0xA0, "FORMAT VERSION X08-02-00"),
                (0x162, "V05.00.00"),
            ] {
                let b = encode_utf16be(txt);
                h[off..off + b.len()].copy_from_slice(&b);
            }
            h[0x3AC..0x3AE].copy_from_slice(&[0x00, 0x00]);
        }
    }
    h[0x160..0x162].copy_from_slice(&[0x16, 0x00]);
    h[0x182..0x184].copy_from_slice(&[0x24, 0xFF]);
    h[0x18C..0x1A0].fill(0x3F);
    h[0x5CC..0x5D0].copy_from_slice(&[0x80, 0x00, 0x00, 0x00]);
    h[0x5D4..0x5D6].copy_from_slice(&[0x0B, 0x0B]);

    let dv = encode_utf16be(&format!("DATA VERSION {}", hdr.data_version));
    if dv.len() != 48 {
        bail!("invalid data_version length: {:?}", hdr.data_version);
    }
    h[0xE0..0xE0 + 48].copy_from_slice(&dv);
    if let Some(ref src) = hdr.source {
        let sb = encode_utf16be(src);
        let copy_len = sb.len().min(0x3E0 - 0x3B0);
        h[0x3B0..0x3B0 + copy_len].copy_from_slice(&sb[..copy_len]);
    }
    h[0x184..0x186].copy_from_slice(&hdr.db_bounds.0.to_be_bytes());
    h[0x186..0x188].copy_from_slice(&hdr.db_bounds.1.to_be_bytes());
    h[0x188..0x18A].copy_from_slice(&hdr.db_bounds.2.to_be_bytes());
    h[0x18A..0x18C].copy_from_slice(&hdr.db_bounds.3.to_be_bytes());
    h[0x5D0..0x5D2].copy_from_slice(&hdr.db_bounds.1.to_be_bytes());
    h[0x5D2..0x5D4].copy_from_slice(&hdr.db_bounds.2.to_be_bytes());

    // Level table at 0x1AC: section 5, level 0, type 0x91, count 1
    let mut p = 0x1ACusize;
    put_u16be(&mut h, p, 1);
    p += 2;
    h[p] = 5;
    h[p + 1] = 1;
    p += 2;
    h[p] = 0;
    h[p + 1] = 0x91;
    put_u16be(&mut h, p + 2, 1);

    // Box table at 0x2AC: section 5, level 0, flag 0, (y1, y0, x0, x1) arc-minutes
    let y1 = (my * 40 + r * 5 + 5) as i16;
    let y0 = (my * 40 + r * 5) as i16;
    let x0 = (lon0 * 60.0).round() as i16;
    let x1 = ((lon0 + cw) * 60.0).round() as i16;
    p = 0x2AC;
    put_u16be(&mut h, p, 1);
    p += 2;
    h[p] = 5;
    h[p + 1] = 1;
    p += 2;
    h[p] = 0;
    h[p + 1] = 0;
    h[p + 2..p + 4].copy_from_slice(&y1.to_be_bytes());
    h[p + 4..p + 6].copy_from_slice(&y0.to_be_bytes());
    h[p + 6..p + 8].copy_from_slice(&x0.to_be_bytes());
    h[p + 8..p + 10].copy_from_slice(&x1.to_be_bytes());

    // Section table at 0x800: 300 slots (X08-03) or 341 slots (X08-02), slot 14 points to TABLE_OFF (0x1000)
    for i in 0..sect_slots {
        put_u32be(&mut h, 0x800 + 6 * i, 0xFFFF_FFFF);
        put_u16be(&mut h, 0x800 + 6 * i + 4, 0);
    }
    put_u32be(&mut h, 0x800 + 6 * 14, addr(TABLE_OFF)?);
    put_u16be(&mut h, 0x800 + 6 * 14 + 4, 1);
    Ok(h)
}

// ---------------------------------------------------------------------------
// Shape / ring quantization & hole cutting
// ---------------------------------------------------------------------------

#[derive(Clone, Debug)]
pub struct Shape {
    pub typ: u16,
    pub floors: u16,
    pub pts: Vec<(i32, i32)>,
}

fn signed_area(coords: &[Coord<f64>]) -> f64 {
    let mut a = 0.0;
    for w in coords.windows(2) {
        a += w[0].x * w[1].y - w[1].x * w[0].y;
    }
    a * 0.5
}

fn densify(pts: &[(i32, i32)]) -> Vec<(i32, i32)> {
    if pts.is_empty() {
        return Vec::new();
    }
    let mut out = Vec::with_capacity(pts.len());
    out.push(pts[0]);
    for w in pts.windows(2) {
        let (x0, y0) = w[0];
        let (x1, y1) = w[1];
        let max_d = (x1 - x0).abs().max((y1 - y0).abs());
        let n = ((max_d + 126) / 127).max(1);
        for i in 1..=n {
            let p = (
                x0 + (((x1 - x0) as f64) * (i as f64) / (n as f64)).round() as i32,
                y0 + (((y1 - y0) as f64) * (i as f64) / (n as f64)).round() as i32,
            );
            if Some(&p) != out.last() {
                out.push(p);
            }
        }
    }
    out
}

pub fn ring_to_shape(ring: &LineString<f64>, lon0: f64, lat0: f64, w: f64, h: f64, typ: u16, floors: u16) -> Option<Shape> {
    if ring.0.len() < 4 {
        return None;
    }
    let mut coords = ring.0.clone();
    // Shipped polygons run clockwise (negative signed area in lon/lat)
    if signed_area(&coords) > 0.0 {
        coords.reverse();
    }
    let unit_coords: Vec<Coord<f64>> = coords
        .iter()
        .map(|c| Coord {
            x: (c.x - lon0) / w * (UNITS as f64),
            y: (c.y - lat0) / h * (UNITS as f64),
        })
        .collect();
    let unit_ls = LineString::new(unit_coords);
    let mut tol = 0.7f64;
    let pts = loop {
        let simp = unit_ls.simplify(&tol);
        let mut q: Vec<(i32, i32)> = Vec::with_capacity(simp.0.len());
        for c in &simp.0 {
            let p = (
                (c.x.round() as i32).clamp(0, UNITS - 1),
                (c.y.round() as i32).clamp(0, UNITS - 1),
            );
            if q.last() != Some(&p) {
                q.push(p);
            }
        }
        let d = densify(&q);
        if d.len() <= MAX_VERTS || tol > 64.0 {
            break d;
        }
        tol *= 2.0;
    };
    let mut final_pts = pts;
    if final_pts.first() != final_pts.last() {
        if let Some(&f) = final_pts.first() {
            final_pts.push(f);
        }
    }
    if final_pts.len() < 4 {
        return None;
    }
    Some(Shape { typ, floors, pts: final_pts })
}

fn poly_bbox(p: &Polygon<f64>) -> (f64, f64, f64, f64) {
    let (mut x0, mut y0, mut x1, mut y1) =
        (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for c in &p.exterior().0 {
        x0 = x0.min(c.x);
        y0 = y0.min(c.y);
        x1 = x1.max(c.x);
        y1 = y1.max(c.y);
    }
    (x0, y0, x1, y1)
}

#[inline]
fn bbox_overlaps(a: (f64, f64, f64, f64), b: (f64, f64, f64, f64)) -> bool {
    a.0 <= b.2 && a.2 >= b.0 && a.1 <= b.3 && a.3 >= b.1
}

/// Split a polygon into hole-free pieces by vertically cutting through each real hole.
pub fn no_holes(poly: &Polygon<f64>) -> Vec<Polygon<f64>> {
    fn split_rec(p: &Polygon<f64>, depth: usize, out: &mut Vec<Polygon<f64>>) {
        let p_area = p.unsigned_area();
        if p_area <= 1e-14 {
            return;
        }
        let min_hole = (1e-14_f64).max(p_area * 1e-9);
        let real_holes: Vec<LineString<f64>> = p
            .interiors()
            .iter()
            .filter(|r| Polygon::new((*r).clone(), vec![]).unsigned_area() > min_hole)
            .cloned()
            .collect();
        if real_holes.is_empty() || depth >= 16 {
            out.push(Polygon::new(p.exterior().clone(), vec![]));
            return;
        }
        let cleaned = Polygon::new(p.exterior().clone(), real_holes.clone());
        let hole_poly = Polygon::new(real_holes[0].clone(), vec![]);
        let (hx0, _hy0, hx1, _hy1) = poly_bbox(&hole_poly);
        let x = hole_poly
            .interior_point()
            .map(|pt| pt.x())
            .filter(|&vx| vx > hx0 && vx < hx1)
            .unwrap_or((hx0 + hx1) * 0.5);
        let (ax, ay, cx, dy) = poly_bbox(&cleaned);
        if !(x > ax && x < cx) {
            out.push(Polygon::new(cleaned.exterior().clone(), vec![]));
            return;
        }
        let left = Rect::new(Coord { x: ax - 1e-6, y: ay - 1e-6 }, Coord { x, y: dy + 1e-6 }).to_polygon();
        let right = Rect::new(Coord { x, y: ay - 1e-6 }, Coord { x: cx + 1e-6, y: dy + 1e-6 }).to_polygon();
        for half in [left, right] {
            let mp = cleaned.intersection(&half);
            for piece in mp.0 {
                split_rec(&piece, depth + 1, out);
            }
        }
    }
    let mut out = Vec::new();
    split_rec(poly, 0, &mut out);
    out
}

fn shape_bytes(s: &Shape) -> Vec<u8> {
    let mut out = Vec::with_capacity(14 + 2 * (s.pts.len().saturating_sub(1)));
    out.extend_from_slice(&(s.pts.len() as u16).to_be_bytes());
    out.extend_from_slice(&s.typ.to_be_bytes());
    out.extend_from_slice(&s.floors.to_be_bytes());
    out.extend_from_slice(&0u16.to_be_bytes());
    out.extend_from_slice(&0xFFFFu16.to_be_bytes());
    out.extend_from_slice(&(s.pts[0].0 as u16).to_be_bytes());
    out.extend_from_slice(&(s.pts[0].1 as u16).to_be_bytes());
    for w in s.pts.windows(2) {
        let dx = (w[1].0 - w[0].0).clamp(-128, 127) as i8;
        let dy = (w[1].1 - w[0].1).clamp(-128, 127) as i8;
        out.push(dx as u8);
        out.push(dy as u8);
    }
    out
}

fn group_bytes(parts: &[(u16, Vec<Shape>)]) -> Vec<u8> {
    let subs: Vec<(u16, &[Shape])> = parts
        .iter()
        .filter(|(_, sh)| !sh.is_empty())
        .map(|(k, sh)| {
            let cap = sh.len().min(MAX_SUBGROUP_SHAPES);
            (*k, &sh[..cap])
        })
        .collect();
    if subs.is_empty() {
        return Vec::new();
    }
    let bodies: Vec<Vec<u8>> = subs
        .iter()
        .map(|(_, sh)| {
            let mut b = Vec::new();
            for s in *sh {
                b.extend_from_slice(&shape_bytes(s));
            }
            b
        })
        .collect();
    let hw = (2 + 2 * subs.len() - 1) as u16;
    let mut out = Vec::new();
    out.extend_from_slice(&(subs.len() as u16).to_be_bytes());
    out.extend_from_slice(&hw.to_be_bytes());
    let mut pos = 2 * hw as usize;
    for (i, ((kind, sh), body)) in subs.iter().zip(bodies.iter()).enumerate() {
        out.extend_from_slice(&(((*kind) << 8) | (sh.len() as u16)).to_be_bytes());
        pos += body.len();
        if i + 1 < subs.len() {
            out.extend_from_slice(&((pos / 2) as u16).to_be_bytes());
        }
    }
    for body in bodies {
        out.extend_from_slice(&body);
    }
    while out.len() % 8 != 0 {
        out.push(0);
    }
    out
}

pub fn build_parcel_record(w0: u16, w1: u16, layers: &BTreeMap<usize, Vec<(u16, Vec<Shape>)>>) -> Vec<u8> {
    let mut table = [(0xFFFFu16, 0u16); TABLE_PAIRS];
    table[TABLE_PAIRS - 1] = (0, 0);
    let mut pos = (TABLE_PAIRS / 2) as u16;
    let mut groups = Vec::new();
    for (&layer, parts) in layers {
        let g = group_bytes(parts);
        if g.is_empty() {
            continue;
        }
        let g_len8 = (g.len() / 8) as u16;
        table[layer] = (pos, g_len8);
        pos += g_len8;
        groups.extend_from_slice(&g);
    }
    let mut geo = Vec::with_capacity(TABLE_PAIRS * 4 + groups.len());
    for &(a, b) in &table {
        geo.extend_from_slice(&a.to_be_bytes());
        geo.extend_from_slice(&b.to_be_bytes());
    }
    geo.extend_from_slice(&groups);

    let mut hdr_w = [0u16; HDR_WORDS];
    hdr_w[0] = w0;
    hdr_w[1] = w1;
    hdr_w[2] = 0x000F;
    hdr_w[3] = 0x0D1C;
    hdr_w[4] = 0x0AB9;
    hdr_w[7] = (HDR_WORDS / 4) as u16;
    hdr_w[8] = (geo.len() / 8) as u16;
    for i in 0..5 {
        hdr_w[9 + 2 * i] = 0xFFFF;
        hdr_w[10 + 2 * i] = 0;
    }
    let mut out = Vec::with_capacity(HDR_WORDS * 2 + geo.len());
    for &w in &hdr_w {
        out.extend_from_slice(&w.to_be_bytes());
    }
    out.extend_from_slice(&geo);
    out
}

// ---------------------------------------------------------------------------
// Per-cell builder
// ---------------------------------------------------------------------------

#[derive(Clone)]
pub struct PolyFeat {
    pub layer: usize,
    pub cls: u16,
    pub floors: u16,
    pub bbox: (f64, f64, f64, f64),
    pub poly: Polygon<f64>,
}

pub fn build_cell_file(cell: Cell, feats: &[&PolyFeat], hdr: &TemplateHeader) -> Result<Option<(Vec<u8>, usize, usize)>> {
    let (my, r, mx, c) = cell;
    let (lon0, lat0, cw, ch) = cell_geo(my, r, mx, c);
    let pw = cw / GRID as f64;
    let ph = ch / GRID as f64;

    let mut rows: BTreeMap<usize, BTreeMap<usize, (Vec<u8>, Vec<u8>)>> = BTreeMap::new();
    let mut total_shapes = 0usize;
    let mut total_verts = 0usize;

    for s in 0..GRID {
        let ry0 = lat0 + s as f64 * ph;
        let ry1 = ry0 + ph;
        // Pre-filter features overlapping this row strip
        let row_feats: Vec<&PolyFeat> = feats
            .iter()
            .copied()
            .filter(|f| f.bbox.1 <= ry1 && f.bbox.3 >= ry0)
            .collect();
        if row_feats.is_empty() {
            continue;
        }
        for k in 0..GRID {
            let rx0 = lon0 + k as f64 * pw;
            let rx1 = rx0 + pw;
            let rbb = (rx0, ry0, rx1, ry1);
            let rect_poly = Rect::new(Coord { x: rx0, y: ry0 }, Coord { x: rx1, y: ry1 }).to_polygon();

            let mut by_layer_cls: BTreeMap<(usize, u16), Vec<Shape>> = BTreeMap::new();
            for f in &row_feats {
                if !bbox_overlaps(f.bbox, rbb) {
                    continue;
                }
                let inter = f.poly.intersection(&rect_poly);
                if inter.0.is_empty() {
                    continue;
                }
                let entry = by_layer_cls.entry((f.layer, f.cls)).or_default();
                for piece in inter.0 {
                    for holefree in no_holes(&piece) {
                        if let Some(sh) = ring_to_shape(holefree.exterior(), rx0, ry0, pw, ph, f.cls, f.floors) {
                            total_verts += sh.pts.len();
                            entry.push(sh);
                        }
                    }
                }
            }
            if by_layer_cls.is_empty() {
                continue;
            }
            let mut layer_map: BTreeMap<usize, Vec<(u16, Vec<Shape>)>> = BTreeMap::new();
            for ((layer, _cls), mut shapes) in by_layer_cls {
                if shapes.is_empty() {
                    continue;
                }
                if shapes.len() > MAX_SUBGROUP_SHAPES {
                    shapes.truncate(MAX_SUBGROUP_SHAPES);
                }
                total_shapes += shapes.len();
                layer_map.entry(layer).or_default().push((AREA_KIND, shapes));
            }
            if layer_map.is_empty() {
                continue;
            }
            let (w0, w1) = parcel_code_l0(my, r, s, mx, c, k);
            let plain = build_parcel_record(w0, w1, &layer_map);
            let comp = match hdr.fmt {
                ClarionFormat::X0803 => zlib_compress_w13(&plain),
                ClarionFormat::X0802 => zlib_compress_w15_pad4(&plain),
            };
            rows.entry(s).or_default().insert(k, (plain, comp));
        }
    }

    if rows.is_empty() {
        return Ok(None);
    }

    let y0 = ((r << 10) | my) as u16;
    let x0 = ((c << 10) | mx) as u16;
    let y1 = ((((r + 1) & 7) << 10) | (my + 1)) as u16;
    let x1 = ((((c + 1) & 7) << 10) | (mx + 1)) as u16;

    let mut d = author_house_header(cell, hdr)?.to_vec();
    d.resize(DIR_OFF, 0);
    let tbl_words: [u16; 10] = [
        10,
        2,
        8,
        1,
        y1,
        y0,
        x0,
        x1,
        0,
        addr(DIR_OFF)? as u16,
    ];
    for (i, &w) in tbl_words.iter().enumerate() {
        put_u16be(&mut d, TABLE_OFF + 2 * i, w);
    }

    let mut dirb = Vec::with_capacity(12 + GRID * 260);
    for &w in &[0x0826u16, GRID as u16, GRID as u16, y0, x0, 0x91] {
        dirb.extend_from_slice(&w.to_be_bytes());
    }
    let mut blocks = Vec::new();
    let dir_end = DIR_OFF + 12 + GRID * 260;
    let mut pos = (dir_end + ALIGN - 1) / ALIGN * ALIGN;

    for s in 0..GRID {
        let Some(cols) = rows.get(&s) else {
            dirb.resize(dirb.len() + 260, 0xFF);
            continue;
        };
        let mut pairs = [[0xFFu8; 8]; 32];
        let mut blk = Vec::new();
        for (&k, (plain, comp)) in cols {
            let mut p = [0u8; 8];
            put_u32be(&mut p, 0, (comp.len() / 2) as u32);
            put_u32be(&mut p, 4, (plain.len() / 2) as u32);
            pairs[2 * k] = p;
            blk.extend_from_slice(comp);
        }
        dirb.extend_from_slice(&addr(pos)?.to_be_bytes());
        for p in &pairs {
            dirb.extend_from_slice(p);
        }
        pad_align(&mut blk, ALIGN);
        pos += blk.len();
        blocks.extend_from_slice(&blk);
    }

    let end_dir = DIR_OFF + dirb.len();
    if d.len() < end_dir {
        d.resize(end_dir, 0);
    }
    d[DIR_OFF..end_dir].copy_from_slice(&dirb);
    pad_align(&mut d, ALIGN);
    d.extend_from_slice(&blocks);
    Ok(Some((d, total_shapes, total_verts)))
}

// ---------------------------------------------------------------------------
// Fast 2-pass PBF extractor & road segment buffering
// ---------------------------------------------------------------------------

fn road_width_m(hw: &str) -> Option<f64> {
    match hw {
        "motorway" => Some(14.0),
        "trunk" => Some(12.0),
        "primary" => Some(11.0),
        "secondary" => Some(10.0),
        "tertiary" => Some(8.0),
        "unclassified" | "residential" => Some(6.0),
        "living_street" => Some(5.0),
        "service" => Some(4.0),
        _ => None,
    }
}

pub const MAX_BUILDING_FLOORS: u16 = 60;
const METRES_PER_FLOOR: f64 = 3.0;

fn parse_leading_f64(raw: &str) -> Option<(f64, &str)> {
    let s = raw.trim().split(';').next()?.trim();
    if s.is_empty() {
        return None;
    }
    let bytes = s.as_bytes();
    let mut i = 0;
    if matches!(bytes[0], b'+' | b'-') {
        i += 1;
    }
    let mut has_digit = false;
    let mut has_dot = false;
    while i < bytes.len() {
        match bytes[i] {
            b'0'..=b'9' => {
                has_digit = true;
                i += 1;
            }
            b'.' | b',' if !has_dot => {
                has_dot = true;
                i += 1;
            }
            _ => break,
        }
    }
    if !has_digit {
        return None;
    }
    let num_str = s[..i].replace(',', ".");
    let v: f64 = num_str.parse().ok()?;
    if !v.is_finite() {
        return None;
    }
    Some((v, s[i..].trim()))
}

/// Extract per-building floor count from OSM ``building:levels`` or ``height`` tags.
/// Returns ``None`` when neither tag provides a positive height/level count (caller falls back to default, e.g. 1).
pub fn parse_building_floors(tags: &[(&str, &str)]) -> Option<u16> {
    let get = |k: &str| tags.iter().find(|&&(tk, _)| tk == k).map(|&(_, v)| v);
    if let Some(raw) = get("building:levels") {
        if let Some((v, _)) = parse_leading_f64(raw) {
            if v > 0.0 {
                let fl = v.round().clamp(1.0, MAX_BUILDING_FLOORS as f64) as u16;
                return Some(fl);
            }
        }
    }
    if let Some(raw) = get("height") {
        if let Some((v, unit)) = parse_leading_f64(raw) {
            if v > 0.0 {
                let u = unit.to_ascii_lowercase();
                let metres = if u.starts_with("ft") || u.starts_with('\'') || u.starts_with("feet") {
                    v * 0.3048
                } else if u.starts_with("cm") {
                    v * 0.01
                } else {
                    v
                };
                if metres > 0.0 {
                    let fl = (metres / METRES_PER_FLOOR)
                        .round()
                        .clamp(1.0, MAX_BUILDING_FLOORS as f64) as u16;
                    return Some(fl);
                }
            }
        }
    }
    None
}

#[derive(Copy, Clone, Debug, Eq, PartialEq)]
enum WayKind {
    Building(Option<u16>),
    Forest,
    Park,
    Water,
    Road(u8), // width in metres
    Populated,
}

fn classify_way(tags: &[(&str, &str)]) -> Option<WayKind> {
    let get = |k: &str| tags.iter().find(|&&(tk, _)| tk == k).map(|&(_, v)| v);
    if let Some(b) = get("building") {
        if b != "no" {
            return Some(WayKind::Building(parse_building_floors(tags)));
        }
    }
    if let Some(hw) = get("highway") {
        if let Some(w) = road_width_m(hw) {
            return Some(WayKind::Road(w as u8));
        }
    }
    if get("natural") == Some("water")
        || matches!(get("landuse"), Some("reservoir") | Some("basin"))
        || get("waterway") == Some("riverbank")
    {
        return Some(WayKind::Water);
    }
    if get("landuse") == Some("forest") || get("natural") == Some("wood") {
        return Some(WayKind::Forest);
    }
    if matches!(get("leisure"), Some("park") | Some("garden") | Some("pitch") | Some("playground"))
        || matches!(get("landuse"), Some("grass") | Some("meadow") | Some("recreation_ground") | Some("village_green"))
        || matches!(get("natural"), Some("heath") | Some("scrub") | Some("grassland"))
    {
        return Some(WayKind::Park);
    }
    if matches!(get("landuse"), Some("residential") | Some("commercial") | Some("industrial") | Some("retail")) {
        return Some(WayKind::Populated);
    }
    None
}

fn buffer_segment_rect(p0: (f64, f64), p1: (f64, f64), half_w_m: f64) -> Option<Polygon<f64>> {
    let mid_lat = (p0.1 + p1.1) * 0.5;
    let kx = 111_320.0 * mid_lat.to_radians().cos().max(0.01);
    let ky = 110_540.0;
    let dx = (p1.0 - p0.0) * kx;
    let dy = (p1.1 - p0.1) * ky;
    let len = (dx * dx + dy * dy).sqrt();
    if len < 0.2 {
        return None;
    }
    let nx = -dy / len * half_w_m / kx;
    let ny = dx / len * half_w_m / ky;
    let ring = vec![
        Coord { x: p0.0 + nx, y: p0.1 + ny },
        Coord { x: p1.0 + nx, y: p1.1 + ny },
        Coord { x: p1.0 - nx, y: p1.1 - ny },
        Coord { x: p0.0 - nx, y: p0.1 - ny },
        Coord { x: p0.0 + nx, y: p0.1 + ny },
    ];
    Some(Polygon::new(LineString::new(ring), vec![]))
}

fn make_closed_poly(pts: &[(f64, f64)]) -> Option<Polygon<f64>> {
    if pts.len() < 3 {
        return None;
    }
    let mut coords: Vec<Coord<f64>> = pts.iter().map(|&(x, y)| Coord { x, y }).collect();
    if coords.first() != coords.last() {
        coords.push(coords[0]);
    }
    if coords.len() < 4 {
        return None;
    }
    let p = Polygon::new(LineString::new(coords), vec![]);
    if p.unsigned_area() <= 1e-13 {
        None
    } else {
        Some(p)
    }
}

pub struct HouseBuildStats {
    pub files_written: usize,
    pub total_bytes: u64,
    pub total_shapes: usize,
    pub total_verts: usize,
    pub cells_selected: usize,
}

fn load_cells_json(path: &Path) -> Result<HashSet<Cell>> {
    let raw: Vec<[i32; 4]> = serde_json::from_slice(&fs::read(path)?)?;
    Ok(raw.into_iter().map(|a| (a[0], a[1], a[2], a[3])).collect())
}

pub fn build_house_from_pbf(
    pbf_path: &Path,
    out_dir: &Path,
    hdr: &TemplateHeader,
    bbox: (f64, f64, f64, f64),
    boundary: Option<&Boundary>,
    cells_filter: Option<&Path>,
    mode: HouseMode,
    floors: u16,
) -> Result<HouseBuildStats> {
    if mode == HouseMode::Off {
        return Ok(HouseBuildStats {
            files_written: 0,
            total_bytes: 0,
            total_shapes: 0,
            total_verts: 0,
            cells_selected: 0,
        });
    }
    let (lon0, lat0, lon1, lat1) = bbox;
    let margin = 0.05;
    let (mlon0, mlat0, mlon1, mlat1) = (lon0 - margin, lat0 - margin, lon1 + margin, lat1 + margin);

    // Pass 1: collect place nodes + candidate ways and their node IDs
    let r1 = ElementReader::from_path(pbf_path).with_context(|| format!("opening {:?}", pbf_path))?;
    let (places, ways) = r1.par_map_reduce(
        |elem| {
            let mut pl: Vec<(f64, f64, bool)> = Vec::new();
            let mut ws: Vec<(WayKind, Vec<i64>)> = Vec::new();
            match elem {
                Element::Node(n) => {
                    let (la, lo) = (n.lat(), n.lon());
                    if la >= lat0 && la <= lat1 && lo >= lon0 && lo <= lon1 {
                        if let Some((_, v)) = n.tags().find(|&(k, _)| k == "place") {
                            if matches!(v, "city" | "town" | "village" | "suburb" | "hamlet") {
                                pl.push((lo, la, matches!(v, "city" | "town")));
                            }
                        }
                    }
                }
                Element::DenseNode(n) => {
                    let (la, lo) = (n.lat(), n.lon());
                    if la >= lat0 && la <= lat1 && lo >= lon0 && lo <= lon1 {
                        if let Some((_, v)) = n.tags().find(|&(k, _)| k == "place") {
                            if matches!(v, "city" | "town" | "village" | "suburb" | "hamlet") {
                                pl.push((lo, la, matches!(v, "city" | "town")));
                            }
                        }
                    }
                }
                Element::Way(w) => {
                    let tags: Vec<_> = w.tags().collect();
                    if let Some(kind) = classify_way(&tags) {
                        let refs: Vec<i64> = w.refs().collect();
                        if refs.len() >= 2 {
                            ws.push((kind, refs));
                        }
                    }
                }
                _ => {}
            }
            (pl, ws)
        },
        || (Vec::new(), Vec::new()),
        |(mut p1, mut w1), (mut p2, mut w2)| {
            p1.append(&mut p2);
            w1.append(&mut w2);
            (p1, w1)
        },
    )?;

    // Build sorted deduplicated node ID vector for compact memory footprint
    let mut need_ids: Vec<i64> = Vec::with_capacity(ways.iter().map(|(_, r)| r.len()).sum());
    for (_, refs) in &ways {
        need_ids.extend_from_slice(refs);
    }
    need_ids.sort_unstable();
    need_ids.dedup();

    // Pass 2: resolve coordinates for needed nodes inside expanded bbox
    let r2 = ElementReader::from_path(pbf_path)?;
    let coords_vec: Vec<(i64, (f64, f64))> = r2.par_map_reduce(
        |elem| {
            let mut out = Vec::new();
            let (id, la, lo) = match elem {
                Element::Node(n) => (n.id(), n.lat(), n.lon()),
                Element::DenseNode(n) => (n.id(), n.lat(), n.lon()),
                _ => return out,
            };
            if la >= mlat0 && la <= mlat1 && lo >= mlon0 && lo <= mlon1 && need_ids.binary_search(&id).is_ok() {
                out.push((id, (lo, la)));
            }
            out
        },
        Vec::new,
        |mut a, mut b| {
            a.append(&mut b);
            a
        },
    )?;
    let coords: HashMap<i64, (f64, f64)> = coords_vec.into_iter().collect();

    // Bin polygons into cells
    let mut feats: Vec<PolyFeat> = Vec::new();
    let mut bld_counts: HashMap<Cell, usize> = HashMap::new();
    let mut pop_cells: HashSet<Cell> = HashSet::new();
    let mut city_cells: HashSet<Cell> = HashSet::new();

    for &(lo, la, is_city) in &places {
        if boundary.map_or(true, |b| b.contains(lo, la)) {
            let c = cell_of(lo, la);
            pop_cells.insert(c);
            if is_city {
                city_cells.insert(c);
            }
        }
    }

    let valid_cells: HashSet<Cell> = box_cells(lon0, lat0, lon1, lat1).into_iter().collect();
    let explicit_cells = match cells_filter {
        Some(p) => Some(load_cells_json(p)?),
        None => None,
    };

    let mut cell_feat_idxs: HashMap<Cell, Vec<usize>> = HashMap::new();
    let push_feat = |feat: PolyFeat,
                     feats: &mut Vec<PolyFeat>,
                     cell_feat_idxs: &mut HashMap<Cell, Vec<usize>>,
                     bld_counts: &mut HashMap<Cell, usize>,
                     is_bld: bool| {
        let bb = feat.bbox;
        if bb.2 < lon0 || bb.0 > lon1 || bb.3 < lat0 || bb.1 > lat1 {
            return;
        }
        let idx = feats.len();
        feats.push(feat);
        for c in box_cells(bb.0.max(lon0), bb.1.max(lat0), bb.2.min(lon1), bb.3.min(lat1)) {
            if valid_cells.contains(&c) {
                cell_feat_idxs.entry(c).or_default().push(idx);
                if is_bld {
                    *bld_counts.entry(c).or_insert(0) += 1;
                }
            }
        }
    };

    for (kind, refs) in ways {
        let pts: Vec<(f64, f64)> = refs.iter().filter_map(|id| coords.get(id).copied()).collect();
        if pts.len() < 2 {
            continue;
        }
        match kind {
            WayKind::Road(w_m) => {
                let half = (w_m as f64) * 0.5;
                for seg in pts.windows(2) {
                    if let Some(poly) = buffer_segment_rect(seg[0], seg[1], half) {
                        let bb = poly_bbox(&poly);
                        push_feat(
                            PolyFeat { layer: ROAD_LAYER, cls: ROAD_CLASS, floors: 0, bbox: bb, poly },
                            &mut feats,
                            &mut cell_feat_idxs,
                            &mut bld_counts,
                            false,
                        );
                    }
                }
            }
            WayKind::Populated => {
                if let Some(poly) = make_closed_poly(&pts) {
                    let bb = poly_bbox(&poly);
                    for c in box_cells(bb.0.max(lon0), bb.1.max(lat0), bb.2.min(lon1), bb.3.min(lat1)) {
                        if valid_cells.contains(&c) {
                            pop_cells.insert(c);
                        }
                    }
                }
            }
            WayKind::Building(_) | WayKind::Forest | WayKind::Park | WayKind::Water => {
                if let Some(poly) = make_closed_poly(&pts) {
                    let bb = poly_bbox(&poly);
                    let (layer, cls, fl, is_bld) = match kind {
                        WayKind::Building(opt_fl) => (BLD_LAYER, BLD_CLASS, opt_fl.unwrap_or(floors), true),
                        WayKind::Forest => (FOREST_LAYER, FOREST_CLASS, 0, false),
                        WayKind::Park => (PARK_LAYER, PARK_CLASS, 0, false),
                        WayKind::Water => (WATER_LAYER, WATER_CLASS, 0, false),
                        _ => unreachable!(),
                    };
                    push_feat(
                        PolyFeat { layer, cls, floors: fl, bbox: bb, poly },
                        &mut feats,
                        &mut cell_feat_idxs,
                        &mut bld_counts,
                        is_bld,
                    );
                }
            }
        }
    }

    // Select cells according to mode & optional explicit cell filter
    let mut target_cells: Vec<Cell> = cell_feat_idxs
        .keys()
        .copied()
        .filter(|c| {
            if let Some(ref set) = explicit_cells {
                if !set.contains(c) {
                    return false;
                }
            }
            match mode {
                HouseMode::Full => pop_cells.contains(c) || bld_counts.get(c).copied().unwrap_or(0) > 0,
                HouseMode::Cities => city_cells.contains(c) || bld_counts.get(c).copied().unwrap_or(0) >= 1000,
                HouseMode::Off => false,
            }
        })
        .collect();
    target_cells.sort();

    let house_dir = out_dir.join("HOUSE001");
    fs::create_dir_all(&house_dir)?;

    let results: Vec<Result<Option<(u64, usize, usize)>>> = target_cells
        .par_iter()
        .map(|&cell| {
            let local: Vec<&PolyFeat> = cell_feat_idxs
                .get(&cell)
                .map(|idxs| idxs.iter().map(|&i| &feats[i]).collect())
                .unwrap_or_default();
            if local.is_empty() {
                return Ok(None);
            }
            match build_cell_file(cell, &local, hdr)? {
                Some((bytes, nsh, nvt)) => {
                    let path = house_dir.join(file_name(cell.0, cell.1, cell.2, cell.3));
                    fs::write(&path, &bytes)?;
                    Ok(Some((bytes.len() as u64, nsh, nvt)))
                }
                None => Ok(None),
            }
        })
        .collect();

    let mut files_written = 0usize;
    let mut total_bytes = 0u64;
    let mut total_shapes = 0usize;
    let mut total_verts = 0usize;
    for r in results {
        if let Some((sz, nsh, nvt)) = r? {
            files_written += 1;
            total_bytes += sz;
            total_shapes += nsh;
            total_verts += nvt;
        }
    }

    Ok(HouseBuildStats {
        files_written,
        total_bytes,
        total_shapes,
        total_verts,
        cells_selected: target_cells.len(),
    })
}

// Keep unused imports quiet if geo changes
#[allow(dead_code)]
fn _unused(_: &MultiPolygon<f64>, _: &BTreeSet<i32>) {}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::clarion::{u16be, u32be, unaddr, zlib_decompress};

    #[test]
    fn test_grid_and_codes() {
        let cell = cell_of(-9.1393, 38.7223);
        let (lon0, lat0, w, h) = cell_geo(cell.0, cell.1, cell.2, cell.3);
        assert!(lon0 <= -9.1393 && -9.1393 <= lon0 + w);
        assert!(lat0 <= 38.7223 && 38.7223 <= lat0 + h);
        let name = file_name(58, 0, 914, 6);
        assert!(name.starts_with('B') && name.ends_with(".DAT"));
        let (w0, w1) = parcel_code_l0(cell.0, cell.1, 3, cell.2, cell.3, 5);
        assert_ne!(w0, 0);
        assert_ne!(w1, 0);
    }

    #[test]
    fn test_header_and_shape_and_hole_cut() {
        let cell = cell_of(-9.1393, 38.7223);
        let hdr = TemplateHeader::default();
        let h = author_house_header(cell, &hdr).unwrap();
        assert_eq!(decode_utf16be(&h[0xA0..0xA0 + 48]), "FORMAT VERSION X08-03-00");
        let hdr7 = TemplateHeader {
            fmt: ClarionFormat::X0802,
            data_version: "14/01/01/01".to_string(),
            ..TemplateHeader::default()
        };
        let h7 = author_house_header(cell, &hdr7).unwrap();
        assert_eq!(decode_utf16be(&h7[0x40..0x40 + 14]), "HITACHI");
        assert_eq!(decode_utf16be(&h7[0x80..0x80 + 26]), "CLA-NAVI05-01");
        assert_eq!(decode_utf16be(&h7[0xA0..0xA0 + 48]), "FORMAT VERSION X08-02-00");
        assert_eq!(&h7[0x3AC..0x3AE], &[0x00, 0x00]);
        assert_eq!(h7[0x800 + 6 * 340 + 4], 0x00);
        assert_eq!(decode_utf16be(&h[0xE0..0xE0 + 48]), "DATA VERSION 18/02/05/01");
        assert_eq!(unaddr(u32be(&h, 0x800 + 6 * 14)), TABLE_OFF);
        assert_eq!(u16be(&h, 0x800 + 6 * 14 + 4), 1);

        // Polygon with interior hole -> cut into hole-free pieces
        let outer = LineString::new(vec![
            Coord { x: 0.0, y: 0.0 },
            Coord { x: 1.0, y: 0.0 },
            Coord { x: 1.0, y: 1.0 },
            Coord { x: 0.0, y: 1.0 },
            Coord { x: 0.0, y: 0.0 },
        ]);
        let hole = LineString::new(vec![
            Coord { x: 0.3, y: 0.3 },
            Coord { x: 0.7, y: 0.3 },
            Coord { x: 0.7, y: 0.7 },
            Coord { x: 0.3, y: 0.7 },
            Coord { x: 0.3, y: 0.3 },
        ]);
        let pieces = no_holes(&Polygon::new(outer, vec![hole]));
        assert!(pieces.len() >= 2);
        assert!(pieces.iter().all(|p| p.interiors().is_empty()));

        // CCW square reversed to CW and densified within int8 delta bounds
        let (lon0, lat0, cw, ch) = cell_geo(cell.0, cell.1, cell.2, cell.3);
        let bld = Polygon::new(
            LineString::new(vec![
                Coord { x: lon0 + 0.002, y: lat0 + 0.002 },
                Coord { x: lon0 + 0.004, y: lat0 + 0.002 },
                Coord { x: lon0 + 0.004, y: lat0 + 0.004 },
                Coord { x: lon0 + 0.002, y: lat0 + 0.004 },
                Coord { x: lon0 + 0.002, y: lat0 + 0.002 },
            ]),
            vec![],
        );
        let bld2 = Polygon::new(
            LineString::new(vec![
                Coord { x: lon0 + 0.005, y: lat0 + 0.002 },
                Coord { x: lon0 + 0.007, y: lat0 + 0.002 },
                Coord { x: lon0 + 0.007, y: lat0 + 0.004 },
                Coord { x: lon0 + 0.005, y: lat0 + 0.004 },
                Coord { x: lon0 + 0.005, y: lat0 + 0.002 },
            ]),
            vec![],
        );
        let feat = PolyFeat {
            layer: BLD_LAYER,
            cls: BLD_CLASS,
            floors: 1,
            bbox: poly_bbox(&bld),
            poly: bld,
        };
        let feat_tall = PolyFeat {
            layer: BLD_LAYER,
            cls: BLD_CLASS,
            floors: 8,
            bbox: poly_bbox(&bld2),
            poly: bld2,
        };
        let (bytes, nsh, _nvt) = build_cell_file(cell, &[&feat, &feat_tall], &hdr).unwrap().unwrap();
        assert!(nsh >= 2);
        assert!(bytes.len() > 0x2200);
        // Check first non-empty row record decompresses with 0x58 0x85 magic and preserves per-shape floors (1 and 8)
        let mut found_floors: Vec<u16> = Vec::new();
        for s in 0..GRID {
            let off = DIR_OFF + 12 + s * 260;
            let row_addr = u32be(&bytes, off);
            if row_addr == 0xFFFF_FFFF {
                continue;
            }
            let base = unaddr(row_addr);
            let mut cur = base;
            for k in 0..GRID {
                let po = off + 4 + 2 * k * 8;
                let cw_w = u32be(&bytes, po);
                if cw_w != 0xFFFF_FFFF {
                    let comp = &bytes[cur..cur + (cw_w as usize) * 2];
                    cur += (cw_w as usize) * 2;
                    assert_eq!(&comp[0..2], &[0x58, 0x85]);
                    let plain = zlib_decompress(comp).unwrap();
                    assert_eq!(u16be(&plain, 4), 0x000F);
                    let geo_off = (u16be(&plain, 14) as usize) * 8;
                    let goff = u16be(&plain, geo_off + 4 * BLD_LAYER) as usize;
                    if goff != 0xFFFF {
                        let gpos = geo_off + goff * 8;
                        let hw = u16be(&plain, gpos + 2) as usize;
                        let scnt = (u16be(&plain, gpos + 4) & 0x0FFF) as usize;
                        let mut sp = gpos + hw * 2;
                        for _ in 0..scnt {
                            let npts = u16be(&plain, sp) as usize;
                            found_floors.push(u16be(&plain, sp + 4));
                            sp += 14 + 2 * (npts - 1);
                        }
                    }
                }
            }
        }
        assert!(found_floors.contains(&1) && found_floors.contains(&8), "got floors: {:?}", found_floors);
        let _ = (cw, ch);
    }

    #[test]
    fn test_parse_building_floors() {
        assert_eq!(parse_building_floors(&[("building", "yes")]), None);
        assert_eq!(parse_building_floors(&[("building", "apartments")]), None);
        assert_eq!(parse_building_floors(&[("building", "yes"), ("building:levels", "5")]), Some(5));
        assert_eq!(parse_building_floors(&[("building", "yes"), ("building:levels", "3.6")]), Some(4));
        assert_eq!(parse_building_floors(&[("building", "yes"), ("building:levels", "2;4")]), Some(2));
        assert_eq!(parse_building_floors(&[("building", "yes"), ("building:levels", "0")]), None);
        assert_eq!(parse_building_floors(&[("building", "yes"), ("building:levels", "999")]), Some(MAX_BUILDING_FLOORS));
        assert_eq!(parse_building_floors(&[("building", "yes"), ("height", "18 m")]), Some(6));
        assert_eq!(parse_building_floors(&[("building", "yes"), ("height", "12,5m")]), Some(4));
        assert_eq!(parse_building_floors(&[("building", "yes"), ("height", "30 ft")]), Some(3));
        assert_eq!(parse_building_floors(&[("building", "yes"), ("height", "1.5")]), Some(1));
        assert_eq!(parse_building_floors(&[("building", "yes"), ("building:levels", "7"), ("height", "30 m")]), Some(7));
        assert_eq!(parse_building_floors(&[("building", "yes"), ("building:levels", "abc"), ("height", "15")]), Some(5));
    }
}
