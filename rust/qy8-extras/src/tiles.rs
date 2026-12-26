// SPDX-License-Identifier: GPL-3.0-or-later
//! Shared Clarion level-1 road-tile (`0x00fa`) parser & link snapper
//! used by both `frway` and `poi`.

use crate::clarion::{code_rc, parcel_code_l1, parcel_metres, u16be, u32be, unaddr, zlib_decompress};
use anyhow::{Context, Result};
use serde::Deserialize;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::PathBuf;

const REFS_MAX: usize = 30;

pub struct TileLink {
    pub cls: u8,
    pub lid: u16,
    /// Relative point-word indices (`q - g`) in geometry order.
    pub vs: Vec<u16>,
    /// Coordinates `(x, y)` inside the parcel (0..2047).
    pub pts: Vec<(u16, u16)>,
}

pub type TileRecs = HashMap<(u16, u16), Vec<TileLink>>;

#[inline]
fn is_zlib_magic(b: &[u8]) -> bool {
    b.len() >= 2 && ((b[0] == 0x58 && b[1] == 0x85) || (b[0] == 0x78 && b[1] == 0x9C))
}

#[inline]
fn is_extended(ln: u32, x: u32) -> bool {
    (ln != 0xFFFF_FFFF && ln != 0x7FFF_FFFF && (ln >> 31) != 0)
        || (ln == 0xFFFF_FFFF && x == 0x7FFF_FFFF)
}

fn parse_00fa_links(plain: &[u8]) -> Option<((u16, u16), Vec<TileLink>)> {
    if plain.len() < 44 || u16be(plain, 4) != 0x00FA {
        return None;
    }
    let nw = plain.len() / 2;
    let w = |i: usize| u16be(plain, 2 * i);
    let code = (w(0), w(1));
    let g = 2 * (w(7) as usize);
    if g + 25 > nw {
        return None;
    }
    let mut out = Vec::new();
    for li in 0..12 {
        let off = w(g + 1 + 2 * li) as usize;
        let cnt = w(g + 2 + 2 * li) as usize;
        if off == 0xFFFF {
            continue;
        }
        let mut p = g + 2 * off;
        for _ in 0..cnt {
            if p + 7 >= nw {
                break;
            }
            let w0 = w(p);
            let l = (w0 & 0x1FFF) as usize;
            let h = 7 + if w0 & 0x2000 != 0 { 1 } else { 0 } + if w0 & 0x4000 != 0 { 2 } else { 0 };
            let max_pts = (w(p + 1) & 0x3FFF) as usize;
            let end = (p + l).saturating_sub(1).min(nw.saturating_sub(1));
            if p + h + 1 >= nw {
                p += l;
                continue;
            }
            let cls = (w(p + 2) >> 12) as u8;
            let mut pts_list: Vec<(usize, u8, Option<u16>)> = vec![(p + h, 0, None)];
            let mut q = p + h + 2;
            let mut prev_y = w(p + h + 1);
            while q + 2 < end {
                if prev_y & 0x2000 != 0 {
                    q += 1;
                }
                q += 1; // level 1 val
                if prev_y & 0x1000 != 0 {
                    q += 1;
                }
                if q >= nw {
                    break;
                }
                let lid = w(q);
                q += 1;
                if pts_list[0].2.is_none() {
                    pts_list[0].2 = Some(lid);
                }
                while q + 1 <= end && q + 1 < nw && pts_list.len() < max_pts {
                    let x = w(q);
                    let y = w(q + 1);
                    q += 2;
                    let last = (x & 0x1000) == 0 || q >= end || pts_list.len() + 1 == max_pts;
                    pts_list.push((q - 2, if last { 2 } else { 1 }, Some(lid)));
                    prev_y = y;
                    if (x & 0x1000) == 0 {
                        break;
                    }
                }
            }
            let mut cur_lid: Option<u16> = None;
            let mut cur_qs: Vec<usize> = Vec::new();
            for (i, &(pq, role, lid_opt)) in pts_list.iter().enumerate() {
                let Some(lid) = lid_opt else { continue };
                if cur_lid != Some(lid) {
                    if let Some(prev_lid) = cur_lid.take() {
                        if cur_qs.len() >= 2 {
                            out.push(TileLink {
                                cls,
                                lid: prev_lid,
                                vs: cur_qs.iter().map(|&qq| (qq - g) as u16).collect(),
                                pts: cur_qs
                                    .iter()
                                    .map(|&qq| (w(qq) & 0x7FF, w(qq + 1) & 0x7FF))
                                    .collect(),
                            });
                        }
                    }
                    cur_qs.clear();
                    if i > 0 && role != 0 {
                        cur_qs.push(pts_list[i - 1].0);
                    }
                    cur_lid = Some(lid);
                }
                cur_qs.push(pq);
            }
            if let Some(prev_lid) = cur_lid {
                if cur_qs.len() >= 2 {
                    out.push(TileLink {
                        cls,
                        lid: prev_lid,
                        vs: cur_qs.iter().map(|&qq| (qq - g) as u16).collect(),
                        pts: cur_qs
                            .iter()
                            .map(|&qq| (w(qq) & 0x7FF, w(qq + 1) & 0x7FF))
                            .collect(),
                    });
                }
            }
            if l == 0 {
                break;
            }
            p += l;
        }
    }
    Some((code, out))
}

pub fn load_tile_records(paths: &[PathBuf]) -> Result<TileRecs> {
    let mut recs: TileRecs = HashMap::new();
    for path in paths {
        let d = fs::read(path).with_context(|| format!("reading tile {:?}", path))?;
        let n_sec = u16be(&d, 0x1AC) as usize;
        let mut lp = 0x1AEusize;
        let mut sp = 0x800usize;
        for _ in 0..n_sec {
            let sid = d[lp];
            let cnt = d[lp + 1] as usize;
            lp += 2;
            let entries: Vec<(u8, u8, u16)> = (0..cnt)
                .map(|i| {
                    let e = &d[lp + 4 * i..lp + 4 * (i + 1)];
                    (e[0], e[1], u16be(e, 2))
                })
                .collect();
            lp += 4 * cnt;
            let a = u32be(&d, sp);
            sp += 6;
            if a == 0xFFFF_FFFF {
                break;
            }
            if sid != 1 {
                continue;
            }
            let taddr = unaddr(a);
            let nw = u16be(&d, taddr) as usize;
            for (li, &(level, typ, _ecnt)) in entries.iter().enumerate() {
                if level != 1 || 1 + li >= nw {
                    continue;
                }
                let o = u16be(&d, taddr + 2 * (1 + li)) as usize;
                if o == 0xFFFF {
                    continue;
                }
                let gcnt = u16be(&d, taddr + 2 * (o + 1)) as usize;
                let body_sz = if sid == 1 || typ == 0x91 { 512usize } else { 256usize };
                for k in 0..gcnt {
                    let ko = taddr + 2 * (o + 2 + 6 * k);
                    let z = u16be(&d, ko + 8) as u32;
                    let tg = u16be(&d, ko + 10) as u32;
                    let doff = unaddr((z << 16) | tg);
                    let mut dp = doff + 12;
                    for _slot in 0..0x20 {
                        let tag = u32be(&d, dp);
                        let ln0 = u32be(&d, dp + 4);
                        let x0 = u32be(&d, dp + 8);
                        let ext = is_extended(ln0, x0);
                        let size = body_sz + if ext { 512 } else { 0 };
                        let raw = &d[dp + 4..dp + 4 + size];
                        if tag != 0xFFFF_FFFF {
                            let mut q = unaddr(tag);
                            let per = if ext { 4 } else { 1 };
                            let mut idx = 0usize;
                            while idx < size / 8 {
                                let ln_raw = u32be(raw, 8 * idx);
                                let x_val = u32be(raw, 8 * idx + 4);
                                let lead = ext && (idx % per == 0);
                                if ln_raw != 0xFFFF_FFFF && ln_raw != 0x7FFF_FFFF {
                                    let flagged = (ln_raw >> 31) != 0;
                                    let ln = ln_raw & 0x7FFF_FFFF;
                                    let n = if is_zlib_magic(&d[q..q + 2]) {
                                        2 * ln as usize
                                    } else {
                                        2 * (ln as usize + x_val as usize)
                                    };
                                    let rec_raw = &d[q..q + n];
                                    q += n;
                                    if idx % 2 == 0 {
                                        let plain = if is_zlib_magic(rec_raw) {
                                            zlib_decompress(rec_raw)?
                                        } else {
                                            rec_raw.to_vec()
                                        };
                                        if let Some((code, links)) = parse_00fa_links(&plain) {
                                            recs.insert(code, links);
                                        }
                                    }
                                    if lead && flagged {
                                        for j in 0..4 {
                                            let slen = u16be(raw, 8 * (idx + 1) + 2 * j);
                                            let ssub = u16be(raw, 8 * (idx + 2) + 2 * j);
                                            if slen == 0xFFFF {
                                                continue;
                                            }
                                            let sn = if is_zlib_magic(&d[q..q + 2]) {
                                                2 * slen as usize
                                            } else {
                                                2 * (slen as usize + ssub as usize)
                                            };
                                            q += sn;
                                        }
                                    }
                                }
                                idx += if lead { 3 } else { 1 };
                            }
                        }
                        dp += 4 + size;
                    }
                }
            }
        }
    }
    Ok(recs)
}

#[derive(Deserialize)]
struct Sidecar {
    records: Vec<SidecarRec>,
}
#[derive(Deserialize)]
struct SidecarRec {
    code: [u16; 2],
    shapes: Vec<SidecarShape>,
}
#[derive(Deserialize)]
struct SidecarShape {
    cls: u8,
    #[serde(default)]
    links: Vec<SidecarLink>,
}
#[derive(Deserialize)]
struct SidecarLink {
    id: u16,
    #[serde(default)]
    way: Option<i64>,
}

pub fn load_way_links(
    paths: &[PathBuf],
    want: &HashSet<i64>,
) -> Result<HashMap<i64, HashSet<((u16, u16), u8, u16)>>> {
    let mut out: HashMap<i64, HashSet<((u16, u16), u8, u16)>> = HashMap::new();
    for path in paths {
        let data = fs::read(path).with_context(|| format!("reading sidecar {:?}", path))?;
        let side: Sidecar = serde_json::from_slice(&data)?;
        for r in side.records {
            let code = (r.code[0], r.code[1]);
            for s in r.shapes {
                for ln in s.links {
                    if let Some(way) = ln.way {
                        if want.contains(&way) {
                            out.entry(way).or_default().insert((code, s.cls, ln.id));
                        }
                    }
                }
            }
        }
    }
    Ok(out)
}

#[inline]
fn seg_dist_foot(px: f64, py: f64, ax: f64, ay: f64, bx: f64, by: f64) -> (f64, f64, f64) {
    let dx = bx - ax;
    let dy = by - ay;
    let l2 = dx * dx + dy * dy;
    let t = if l2 == 0.0 {
        0.0
    } else {
        (((px - ax) * dx + (py - ay) * dy) / l2).clamp(0.0, 1.0)
    };
    let fx = ax + t * dx;
    let fy = ay + t * dy;
    ((px - fx).hypot(py - fy), fx, fy)
}

pub fn snap_link_points(
    tile_recs: &TileRecs,
    la: u16,
    lo: u16,
    x: u16,
    y: u16,
    lat: f64,
    links: Option<&HashSet<((u16, u16), u8, u16)>>,
) -> Option<(Vec<(u8, u8, u16)>, u16, u16)> {
    let (row, col) = code_rc(la, lo)?;
    let (mx, my) = parcel_metres(lat);
    let mut best: Option<(f64, Vec<u16>, (u16, u16))> = None;
    for dr in [0i64, -1, 1] {
        for dc in [0i64, -1, 1] {
            let code = parcel_code_l1(row + dr, col + dc);
            let Some(tlinks) = tile_recs.get(&code) else { continue };
            if let Some(filter) = links {
                if !filter.iter().any(|k| k.0 == code) {
                    continue;
                }
            }
            let px = (x as f64 - 2048.0 * dc as f64) * mx;
            let py = (y as f64 - 2048.0 * dr as f64) * my;
            for tl in tlinks {
                if let Some(filter) = links {
                    if !filter.contains(&(code, tl.cls, tl.lid)) {
                        continue;
                    }
                }
                for w in tl.pts.windows(2) {
                    let (d, _, _) = seg_dist_foot(
                        px,
                        py,
                        w[0].0 as f64 * mx,
                        w[0].1 as f64 * my,
                        w[1].0 as f64 * mx,
                        w[1].1 as f64 * my,
                    );
                    if best.as_ref().map_or(true, |(bd, _, _)| d < *bd) {
                        best = Some((d, tl.vs.clone(), code));
                    }
                }
            }
        }
    }
    let (_, mut vs, code) = best?;
    if vs.len() > REFS_MAX {
        let step = (vs.len() - 1) as f64 / (REFS_MAX - 1) as f64;
        vs = (0..REFS_MAX)
            .map(|i| vs[(i as f64 * step).round() as usize])
            .collect();
    }
    if links.is_none() && vs.len() >= 2 {
        let sv = vs[0];
        let ev = *vs.last().unwrap();
        let (t0, t1) = if sv < ev { (2, 3) } else { (4, 5) };
        return Some((vec![(t0, 0x40, sv), (t1, 0x40, ev)], code.0, code.1));
    }
    let n = vs.len();
    let mut refs: Vec<(u8, u8, u16)> = vs
        .into_iter()
        .enumerate()
        .map(|(i, v)| (2, if i == 0 || i + 1 == n { 0x40 } else { 0 }, v))
        .collect();
    if let Some(last) = refs.last_mut() {
        last.0 = 3;
    }
    Some((refs, code.0, code.1))
}

fn nearest_link_in_parcel(
    tlinks: &[TileLink],
    px_u: f64,
    py_u: f64,
    lat: f64,
) -> Option<(f64, Vec<(u8, u8, u16)>, u16, u16)> {
    let (mx, my) = parcel_metres(lat);
    let px = px_u * mx;
    let py = py_u * my;
    let mut best: Option<(f64, &TileLink, f64, f64)> = None;
    for tl in tlinks {
        if tl.vs.len() < 2 {
            continue;
        }
        for w in tl.pts.windows(2) {
            let (d, fx, fy) = seg_dist_foot(
                px,
                py,
                w[0].0 as f64 * mx,
                w[0].1 as f64 * my,
                w[1].0 as f64 * mx,
                w[1].1 as f64 * my,
            );
            if best.as_ref().map_or(true, |(bd, _, _, _)| d < *bd) {
                best = Some((d, tl, fx / mx, fy / my));
            }
        }
    }
    let (dist, tl, fx, fy) = best?;
    let sv = tl.vs[0];
    let ev = *tl.vs.last().unwrap();
    let (t0, t1) = if sv < ev { (2, 3) } else { (4, 5) };
    let fx_i = fx.round().clamp(0.0, 2047.0) as u16;
    let fy_i = fy.round().clamp(0.0, 2047.0) as u16;
    Some((dist, vec![(t0, 0x40, sv), (t1, 0x40, ev)], fx_i, fy_i))
}

/// Snap `(la, lo, x, y)` to nearest road link in its own parcel, or the 8 neighbours.
/// Returns `(refs, fx, fy, glat, glon)`.
pub fn snap_facility(
    tile_recs: &TileRecs,
    la: u16,
    lo: u16,
    x: u16,
    y: u16,
    lat: f64,
    search_neighbors: bool,
) -> Option<(Vec<(u8, u8, u16)>, u16, u16, u16, u16)> {
    if let Some(tlinks) = tile_recs.get(&(la, lo)) {
        if let Some((_d, refs, fx, fy)) = nearest_link_in_parcel(tlinks, x as f64, y as f64, lat) {
            return Some((refs, fx, fy, la, lo));
        }
    }
    if !search_neighbors {
        return None;
    }
    let (row, col) = code_rc(la, lo)?;
    let mut best: Option<(f64, Vec<(u8, u8, u16)>, u16, u16, u16, u16)> = None;
    for dr in [-1i64, 0, 1] {
        for dc in [-1i64, 0, 1] {
            if dr == 0 && dc == 0 {
                continue;
            }
            let (nla, nlo) = parcel_code_l1(row + dr, col + dc);
            let Some(tlinks) = tile_recs.get(&(nla, nlo)) else { continue };
            let nx = x as f64 - 2048.0 * dc as f64;
            let ny = y as f64 - 2048.0 * dr as f64;
            if let Some((d, refs, fx, fy)) = nearest_link_in_parcel(tlinks, nx, ny, lat) {
                if best.as_ref().map_or(true, |(bd, _, _, _, _, _)| d < *bd) {
                    best = Some((d, refs, fx, fy, nla, nlo));
                }
            }
        }
    }
    best.map(|(_, refs, fx, fy, nla, nlo)| (refs, fx, fy, nla, nlo))
}
