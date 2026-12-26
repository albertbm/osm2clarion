// SPDX-License-Identifier: GPL-3.0-or-later
//! Native QY8 REFER001/FRWAY*.DAT (motorway entrances/exits) builder
//! with Clarion level-1 road-tile parsing and shape-sidecar link snapping.

use crate::clarion::{
    addr, build_trie, dist_m, even_bytes, pack_frame, pad_align, parcel_latlon, parcel_point,
    put_u16be, put_u32be, read_frame_blocks, strip_pad, tail_table, u16be, u32be, unaddr,
    unwrap_cmp, wrap_cmp, SpatialLadder, ALIGN,
};
use crate::tiles::{load_tile_records, load_way_links, snap_link_points, TileRecs};
use anyhow::{bail, Result};
use serde::Deserialize;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

pub const FRWAY_CR: usize = 12;
pub const FRWAY_KW: usize = 1;
pub const FRWAY_ROW_W: usize = 9;
pub const FRWAY_ROUTE_PER: usize = 2500;
pub const FRWAY_MAIN_PER: usize = 1200;
pub const FRWAY_TRIE_AT: usize = 0x1100;
pub const FRWAY_EXIT: u16 = 0x1000;
pub const FRWAY_ENTRANCE: u16 = 0x1800;
const TWIN_M: f64 = 300.0;

#[derive(Debug, Clone, Deserialize)]
pub struct RampInput {
    pub route: String,
    pub kind: String,
    pub name: String,
    #[serde(default)]
    pub way: Option<i64>,
    pub lat: f64,
    pub lon: f64,
}

#[derive(Debug, Clone)]
pub struct FrwayRamp {
    pub name: Vec<u8>,
    pub levels: Vec<u16>,
    pub attr: u16,
    #[allow(dead_code)]
    pub index: u16,
    pub lat_w: u16,
    pub lon_w: u16,
    pub xw: u16,
    pub y: u16,
    pub glat: u16,
    pub glon: u16,
    pub refs: Vec<(u8, u8, u16)>,
    #[allow(dead_code)]
    pub first: bool,
}

pub struct ParsedFrway {
    pub prefix: Vec<u8>,
    pub df: Vec<u8>,
    pub routes: Vec<(Vec<u8>, Vec<FrwayRamp>)>,
}

fn frway_key_text(number: &[u8]) -> Vec<u8> {
    number
        .iter()
        .map(|&c| if c.is_ascii_alphanumeric() { c } else { b' ' })
        .collect()
}

fn frway_route_keys(numbers: &[Vec<u8>]) -> BTreeMap<Vec<u8>, Vec<u8>> {
    let mut out = BTreeMap::new();
    for n in numbers {
        let mut chosen = n.clone();
        for i in 1..=n.len() {
            let pfx = &n[..i];
            if !numbers.iter().any(|m| m != n && m.starts_with(pfx)) {
                chosen = pfx.to_vec();
                break;
            }
        }
        out.insert(n.clone(), chosen);
    }
    out
}

pub fn encode_frway_route(number: &[u8], levels: &[u16], first: u32, count: u16) -> Vec<u8> {
    let nm = even_bytes(number);
    let mut body = Vec::with_capacity(8 + 2 * levels.len() + nm.len());
    body.extend_from_slice(&first.to_be_bytes());
    body.extend_from_slice(&count.to_be_bytes());
    body.push(levels.len() as u8);
    body.push((nm.len() / 2) as u8);
    for &lv in levels {
        body.extend_from_slice(&lv.to_be_bytes());
    }
    body.extend_from_slice(&nm);
    let total = 2 + body.len();
    let mut out = Vec::with_capacity(total);
    let w0 = (0x14u16 << 11) | ((total / 2) as u16);
    out.extend_from_slice(&w0.to_be_bytes());
    out.extend_from_slice(&body);
    out
}

pub fn parse_frway_route(r: &[u8]) -> (Vec<u8>, Vec<u16>, usize, usize) {
    let first = u32be(r, 2) as usize;
    let count = u16be(r, 6) as usize;
    let nl = r[8] as usize;
    let nmw = r[9] as usize;
    let mut levels = Vec::with_capacity(nl);
    for i in 0..nl {
        levels.push(u16be(r, 10 + 2 * i));
    }
    let o = 10 + 2 * nl;
    let num = strip_pad(&r[o..o + 2 * nmw]);
    (num, levels, first, count)
}

pub fn encode_frway_ramp(rm: &FrwayRamp, index: u16, first: bool) -> Result<Vec<u8>> {
    let nm = even_bytes(&rm.name);
    let ref_b_len = rm.refs.len() * 4;
    let mut body = Vec::with_capacity(22 + ref_b_len + 2 * rm.levels.len() + nm.len());
    body.extend_from_slice(&rm.lat_w.to_be_bytes());
    body.extend_from_slice(&rm.lon_w.to_be_bytes());
    body.extend_from_slice(&rm.xw.to_be_bytes());
    body.extend_from_slice(&rm.y.to_be_bytes());
    body.push(((4 + ref_b_len) / 2) as u8);
    body.push(0);
    body.extend_from_slice(&rm.glat.to_be_bytes());
    body.extend_from_slice(&rm.glon.to_be_bytes());
    for &(tag, fl, v) in &rm.refs {
        body.push(tag);
        body.push(fl);
        body.extend_from_slice(&v.to_be_bytes());
    }
    body.push(rm.levels.len() as u8);
    body.push(1);
    body.push(1);
    body.push((nm.len() / 2) as u8);
    for &lv in &rm.levels {
        body.extend_from_slice(&lv.to_be_bytes());
    }
    body.extend_from_slice(&rm.attr.to_be_bytes());
    body.extend_from_slice(&index.to_be_bytes());
    body.extend_from_slice(&nm);
    let flags: u16 = if first { 0x0C } else { 0x0D };
    let total = 2 + body.len();
    if total / 2 >= 0x800 {
        bail!("FRWAY ramp record too large: {}", total);
    }
    let mut out = Vec::with_capacity(total);
    out.extend_from_slice(&((flags << 11) | ((total / 2) as u16)).to_be_bytes());
    out.extend_from_slice(&body);
    Ok(out)
}

pub fn parse_frway_ramp(r: &[u8]) -> Result<FrwayRamp> {
    let lat_w = u16be(r, 2);
    let lon_w = u16be(r, 4);
    let xw = u16be(r, 6);
    let y = u16be(r, 8);
    let nref = (r[10] as usize * 2 - 4) / 4;
    let glat = u16be(r, 12);
    let glon = u16be(r, 14);
    let mut refs = Vec::with_capacity(nref);
    for i in 0..nref {
        let o = 16 + 4 * i;
        refs.push((r[o], r[o + 1], u16be(r, o + 2)));
    }
    let mut o = 16 + 4 * nref;
    let nl = r[o] as usize;
    let nmw = r[o + 3] as usize;
    if (r[o + 1], r[o + 2]) != (1, 1) {
        bail!("unexpected FRWAY ramp field widths");
    }
    o += 4;
    let mut levels = Vec::with_capacity(nl);
    for _ in 0..nl {
        levels.push(u16be(r, o));
        o += 2;
    }
    let attr = u16be(r, o);
    let index = u16be(r, o + 2);
    o += 4;
    let name = strip_pad(&r[o..o + 2 * nmw]);
    if o + 2 * nmw != r.len() {
        bail!("FRWAY ramp trailing bytes");
    }
    Ok(FrwayRamp {
        name,
        levels,
        attr,
        index,
        lat_w,
        lon_w,
        xw,
        y,
        glat,
        glon,
        refs,
        first: (r[0] >> 3) == 0x0C,
    })
}

pub fn read_frway_qy8(raw: &[u8]) -> Result<ParsedFrway> {
    let dfr = unaddr(u32be(raw, 0x800 + 6 * 7));
    let df = raw[dfr..dfr + 0x200].to_vec();
    let rt_base = unaddr(u32be(&df, 0x24));
    let mn_base = unaddr(u32be(&df, 0x82));
    let rt_tail = unaddr(u32be(&df, 0x11A));
    let mn_tail = unaddr(u32be(&df, 0x13A));
    let rt_recs = read_frame_blocks(raw, rt_base, rt_tail)?;
    let mn_recs = read_frame_blocks(raw, mn_base, mn_tail)?;
    let mut routes = Vec::with_capacity(rt_recs.len());
    for r in &rt_recs {
        let (num, _lv, first, count) = parse_frway_route(r);
        let mut ramps = Vec::with_capacity(count);
        for m in &mn_recs[first..first + count] {
            ramps.push(parse_frway_ramp(m)?);
        }
        routes.push((num, ramps));
    }
    Ok(ParsedFrway {
        prefix: raw[..FRWAY_TRIE_AT].to_vec(),
        df,
        routes,
    })
}

pub fn assemble_frway_qy8(
    prefix: &[u8],
    df_tmpl: &[u8],
    routes: &[(Vec<u8>, Vec<FrwayRamp>)],
) -> Result<Vec<u8>> {
    let mut routes_s: Vec<&(Vec<u8>, Vec<FrwayRamp>)> = routes.iter().collect();
    routes_s.sort_by(|a, b| a.0.cmp(&b.0));
    let key_texts: Vec<Vec<u8>> = routes_s.iter().map(|(n, _)| frway_key_text(n)).collect();
    let key_map = frway_route_keys(&key_texts);

    let mut keys = Vec::new();
    let mut rows = Vec::new();
    let mut rt_recs = Vec::new();
    let mut mn_recs = Vec::new();

    for ((num, ramps), kt) in routes_s.iter().zip(key_texts.iter()) {
        if ramps.is_empty() {
            continue;
        }
        let lv = &ramps[0].levels;
        keys.push((key_map[kt].clone(), rows.len(), 1));
        let mut row = Vec::with_capacity(18);
        for i in 0..5 {
            row.extend_from_slice(&lv.get(i).copied().unwrap_or(0xFFFF).to_be_bytes());
        }
        row.extend_from_slice(&0xFFFFu16.to_be_bytes());
        row.extend_from_slice(&0u16.to_be_bytes());
        row.extend_from_slice(&(rt_recs.len() as u32).to_be_bytes());
        rows.push(row);

        rt_recs.push(encode_frway_route(
            num,
            lv,
            mn_recs.len() as u32,
            ramps.len() as u16,
        ));
        for (j, rm) in ramps.iter().enumerate() {
            mn_recs.push(encode_frway_ramp(rm, j as u16, j == 0)?);
        }
    }

    keys.sort_by(|a, b| a.0.cmp(&b.0));
    let (node, first) = build_trie(&keys, FRWAY_CR, FRWAY_KW, FRWAY_ROW_W);

    let mut out = Vec::with_capacity(prefix.len() + node.len() + 65536);
    out.extend_from_slice(prefix);
    put_u32be(&mut out, 0x1006, (node.len() / 2) as u32);
    put_u16be(&mut out, 0x100E, first);
    put_u32be(&mut out, 0x1016, (rows.len() * FRWAY_ROW_W) as u32);
    out.extend_from_slice(&node);
    pad_align(&mut out, ALIGN);

    let rows_off = out.len();
    put_u32be(&mut out, 0x1012, addr(rows_off)?);
    for r in &rows {
        out.extend_from_slice(r);
    }
    pad_align(&mut out, ALIGN);

    let dfr = out.len();
    out.extend_from_slice(df_tmpl);

    let rt_off = out.len();
    let (rt_blob, rt_blocks) = pack_frame(&rt_recs, FRWAY_ROUTE_PER);
    out.extend_from_slice(&rt_blob);
    pad_align(&mut out, ALIGN);

    let mn_off = out.len();
    let (mn_blob, mn_blocks) = pack_frame(&mn_recs, FRWAY_MAIN_PER);
    out.extend_from_slice(&mn_blob);
    pad_align(&mut out, ALIGN);

    let rt_tail_off = out.len();
    out.extend_from_slice(&tail_table(&rt_blocks, FRWAY_ROUTE_PER as u16));
    pad_align(&mut out, ALIGN);

    let mn_tail_off = out.len();
    out.extend_from_slice(&tail_table(&mn_blocks, FRWAY_MAIN_PER as u16));
    pad_align(&mut out, ALIGN);

    put_u32be(&mut out, 0x800 + 6 * 7, addr(dfr)?);
    put_u16be(&mut out, 0x800 + 6 * 7 + 4, 2);
    put_u32be(&mut out, dfr + 0x24, addr(rt_off)?);
    put_u32be(&mut out, dfr + 0x28, (rt_blob.len() / 2) as u32);
    put_u32be(&mut out, dfr + 0x82, addr(mn_off)?);
    put_u32be(&mut out, dfr + 0x86, (mn_blob.len() / 2) as u32);
    put_u32be(&mut out, dfr + 0x11A, addr(rt_tail_off)?);
    put_u32be(&mut out, dfr + 0x13A, addr(mn_tail_off)?);
    put_u16be(
        &mut out,
        dfr + 0x30,
        rt_recs.iter().map(|r| r.len() / 2).max().unwrap_or(0) as u16,
    );
    put_u16be(
        &mut out,
        dfr + 0x8E,
        mn_recs.iter().map(|r| r.len() / 2).max().unwrap_or(0) as u16,
    );
    let max_ref_w = mn_recs.iter().map(|r| r[10] as u16).max().unwrap_or(0);
    put_u16be(&mut out, dfr + 0x90, 2 * max_ref_w + 10);
    Ok(out)
}

pub fn cmd_frway_check(stock_cmp: &Path, stock_ind: &Path) -> Result<()> {
    let raw = unwrap_cmp(&fs::read(stock_cmp)?, &fs::read(stock_ind)?)?;
    let fw = read_frway_qy8(&raw)?;
    let rebuilt = assemble_frway_qy8(&fw.prefix, &fw.df, &fw.routes)?;
    let fw2 = read_frway_qy8(&rebuilt)?;
    let r1: usize = fw.routes.iter().map(|(_, rs)| rs.len()).sum();
    let r2: usize = fw2.routes.iter().map(|(_, rs)| rs.len()).sum();
    if fw2.routes.len() != fw.routes.len() || r1 != r2 || r1 == 0 {
        bail!("FRWAY round-trip mismatch: {} vs {}", r1, r2);
    }
    println!(
        "FRWAY ROUNDTRIP OK: routes={} ramps={} size={} B (stock={} B)",
        fw.routes.len(),
        r1,
        rebuilt.len(),
        raw.len()
    );
    Ok(())
}

pub fn build_frway_with_tiles(
    stock_cmp_b: &[u8],
    stock_ind_b: &[u8],
    ladders: &SpatialLadder,
    ramps: &[RampInput],
    tile_recs: &TileRecs,
    shape_paths: &[PathBuf],
    boundary: Option<&crate::clarion::Boundary>,
    bbox: (f64, f64, f64, f64),
    country_num: u16,
    out_dir: &Path,
) -> Result<(usize, usize, usize, usize, usize, usize, usize, usize)> {
    let (lon0, lat0, lon1, lat1) = bbox;
    let inside = |lo: f64, la: f64| -> bool {
        if !(lat0 <= la && la <= lat1 && lon0 <= lo && lo <= lon1) {
            return false;
        }
        match boundary {
            Some(b) => b.contains(lo, la),
            None => true,
        }
    };
    let raw = unwrap_cmp(stock_cmp_b, stock_ind_b)?;
    let fw = read_frway_qy8(&raw)?;
    let want_ways: HashSet<i64> = ramps.iter().filter_map(|r| r.way).collect();
    let way_map = if !shape_paths.is_empty() {
        load_way_links(shape_paths, &want_ways)?
    } else {
        HashMap::new()
    };

    let mut by_route: BTreeMap<Vec<u8>, Vec<FrwayRamp>> = BTreeMap::new();
    let mut kept_outside = 0usize;
    for (rnum, rlist) in &fw.routes {
        for rm in rlist {
            let (la, lo) = parcel_latlon(rm.lat_w, rm.lon_w, rm.xw & 0x7FF, rm.y);
            if !inside(lo, la) {
                by_route.entry(rnum.clone()).or_default().push(rm.clone());
                kept_outside += 1;
            }
        }
    }

    let mut seen_twins: HashMap<(Vec<u8>, u8, Vec<u8>), Vec<(f64, f64)>> = HashMap::new();
    let mut snapped_way = 0usize;
    let mut snapped_near = 0usize;
    let mut skipped_twin = 0usize;
    let mut skipped_no_road = 0usize;

    for rm in ramps {
        let route_s = rm.route.trim().to_uppercase();
        let name_s: String = rm
            .name
            .to_uppercase()
            .split_whitespace()
            .collect::<Vec<_>>()
            .join(" ")
            .chars()
            .take(40)
            .collect();
        if route_s.is_empty() || name_s.is_empty() {
            continue;
        }
        if !inside(rm.lon, rm.lat) {
            continue;
        }
        let rnum = route_s.into_bytes();
        let name_b = name_s.into_bytes();
        let kind_i = if rm.kind == "entrance" { 1u8 } else { 0u8 };
        let tkey = (rnum.clone(), kind_i, name_b.clone());
        let twins = seen_twins.entry(tkey).or_default();
        if twins.iter().any(|&(pla, plo)| dist_m(rm.lat, rm.lon, pla, plo) < TWIN_M) {
            skipped_twin += 1;
            continue;
        }

        let (lat_w, lon_w, x, y) = parcel_point(rm.lat, rm.lon);
        let mut snap = rm
            .way
            .and_then(|wid| way_map.get(&wid))
            .and_then(|ws| snap_link_points(tile_recs, lat_w, lon_w, x, y, rm.lat, Some(ws)));
        if snap.is_some() {
            snapped_way += 1;
        } else {
            snap = snap_link_points(tile_recs, lat_w, lon_w, x, y, rm.lat, None);
            if snap.is_some() {
                snapped_near += 1;
            }
        }
        let Some((refs, glat, glon)) = snap else {
            skipped_no_road += 1;
            continue;
        };
        twins.push((rm.lat, rm.lon));
        let mut lv = ladders.nearest(rm.lat, rm.lon);
        lv.truncate(4);
        by_route.entry(rnum).or_default().push(FrwayRamp {
            name: name_b,
            levels: lv,
            attr: if kind_i == 1 { FRWAY_ENTRANCE } else { FRWAY_EXIT },
            index: 0,
            lat_w,
            lon_w,
            xw: 0x0800 | x,
            y,
            glat,
            glon,
            refs,
            first: false,
        });
    }

    let mut routes: Vec<(Vec<u8>, Vec<FrwayRamp>)> = by_route.into_iter().collect();
    for (_, lst) in &mut routes {
        lst.sort_by(|a, b| (a.lat_w, a.lon_w, &a.name).cmp(&(b.lat_w, b.lon_w, &b.name)));
    }
    let out_plain = assemble_frway_qy8(&fw.prefix, &fw.df, &routes)?;
    let check = read_frway_qy8(&out_plain)?;
    let n_ramps: usize = check.routes.iter().map(|(_, rs)| rs.len()).sum();
    let (cmp_b, ind_b) = wrap_cmp(&out_plain);
    let out_r1 = out_dir.join("REFER001");
    fs::create_dir_all(&out_r1)?;
    fs::write(out_r1.join(format!("FRWAY{:03}.DAT.cmp", country_num)), &cmp_b)?;
    fs::write(out_r1.join(format!("FRWAY{:03}.DAT.ind", country_num)), &ind_b)?;
    Ok((
        routes.len(),
        n_ramps,
        kept_outside,
        snapped_way,
        snapped_near,
        skipped_twin,
        skipped_no_road,
        cmp_b.len(),
    ))
}

pub fn build_frway(
    stock_cmp_b: &[u8],
    stock_ind_b: &[u8],
    ladders: &SpatialLadder,
    ramps: &[RampInput],
    tile_paths: &[PathBuf],
    shape_paths: &[PathBuf],
    boundary: Option<&crate::clarion::Boundary>,
    bbox: (f64, f64, f64, f64),
    country_num: u16,
    out_dir: &Path,
) -> Result<(usize, usize, usize, usize, usize, usize, usize, usize)> {
    let tile_recs = load_tile_records(tile_paths)?;
    build_frway_with_tiles(
        stock_cmp_b,
        stock_ind_b,
        ladders,
        ramps,
        &tile_recs,
        shape_paths,
        boundary,
        bbox,
        country_num,
        out_dir,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_frway_roundtrip() {
        let (lw, lo_w, x, y) = parcel_point(38.7223, -9.1393);
        let rm = FrwayRamp {
            name: b"SAIDA 1".to_vec(),
            levels: vec![26, 10, 6, 35],
            attr: FRWAY_EXIT,
            index: 0,
            lat_w: lw,
            lon_w: lo_w,
            xw: 0x0800 | x,
            y,
            glat: lw,
            glon: lo_w,
            refs: vec![(2, 64, 1), (3, 64, 2)],
            first: true,
        };
        let pfx = vec![0u8; FRWAY_TRIE_AT];
        let df = vec![0u8; 0x200];
        let bin = assemble_frway_qy8(&pfx, &df, &[(b"A1".to_vec(), vec![rm.clone()]), (b"A2".to_vec(), vec![rm])]).unwrap();
        let back = read_frway_qy8(&bin).unwrap();
        assert_eq!(back.routes.len(), 2);
        assert_eq!(back.routes[0].1[0].name, b"SAIDA 1");
        assert_eq!(back.routes[0].1[0].xw & 0x0800, 0x0800);
    }

    #[test]
    fn test_frway_boundary_preserves_outside_polygon_inside_bbox() {
        let (lw1, lo1, x1, y1) = parcel_point(39.0, -9.0); // inside polygon
        let (lw2, lo2, x2, y2) = parcel_point(39.0, -7.0); // inside bbox, outside polygon
        let mk_rm = |nm: &[u8], lw, lo, x, y| FrwayRamp {
            name: nm.to_vec(), levels: vec![26, 10, 6, 35], attr: FRWAY_EXIT, index: 0,
            lat_w: lw, lon_w: lo, xw: 0x0800 | x, y, glat: lw, glon: lo,
            refs: vec![(2, 64, 1), (3, 64, 2)], first: true,
        };
        let pfx = vec![0u8; FRWAY_TRIE_AT];
        let df = vec![0u8; 0x200];
        let bin = assemble_frway_qy8(
            &pfx, &df, &[(b"A1".to_vec(), vec![mk_rm(b"IN", lw1, lo1, x1, y1), mk_rm(b"OUT", lw2, lo2, x2, y2)])],
        ).unwrap();
        let (cmp_b, ind_b) = wrap_cmp(&bin);
        let mut wkb = Vec::new();
        wkb.push(1u8);
        wkb.extend_from_slice(&3u32.to_le_bytes());
        wkb.extend_from_slice(&1u32.to_le_bytes());
        let pts = [(-10.0f64, 38.0f64), (-8.0, 38.0), (-8.0, 43.0), (-10.0, 43.0), (-10.0, 38.0)];
        wkb.extend_from_slice(&(pts.len() as u32).to_le_bytes());
        for (px, py) in pts {
            wkb.extend_from_slice(&px.to_le_bytes());
            wkb.extend_from_slice(&py.to_le_bytes());
        }
        let tmp = std::env::temp_dir().join(format!("qy8_fw_bnd_{}", std::process::id()));
        fs::create_dir_all(&tmp).unwrap();
        let wkb_path = tmp.join("poly.wkb");
        fs::write(&wkb_path, &wkb).unwrap();
        let bnd = crate::clarion::Boundary::from_wkb_file(&wkb_path).unwrap();
        let ladders = crate::clarion::SpatialLadder::from_pts(vec![(39.0, -9.0, vec![26, 10, 6, 35])]);
        let (routes, n_ramps, kept, ..) = build_frway_with_tiles(
            &cmp_b, &ind_b, &ladders, &[], &TileRecs::default(), &[], Some(&bnd), (-10.0, 38.0, -6.0, 43.0), 27, &tmp,
        ).unwrap();
        let _ = fs::remove_dir_all(&tmp);
        assert_eq!((routes, n_ramps, kept), (1, 1, 1));
    }
}
