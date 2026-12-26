// SPDX-License-Identifier: GPL-3.0-or-later
//! Native QY8 REFER002/POINT*.DAT (EV Charging Stations) & COORD001.DAT builder.

use crate::clarion::{
    addr, even_bytes, pack_frame, pad_align, parcel_latlon, parcel_point, put_u16be, put_u32be,
    read_frame_blocks, strip_pad, tail_table, u16be, u32be, unaddr, SpatialLadder, ALIGN, L1_MASK,
    L2_MASK,
};
use anyhow::{bail, Context, Result};
use serde::Deserialize;
use std::collections::BTreeMap;
use std::fs;
use std::path::Path;

pub const EV_CATEGORY: u16 = 0x77;
pub const EV_LANG: u16 = 63;
pub const EV_FAC_PER: usize = 1000;
pub const EV_INF_PER: usize = 400;
pub const EV_LEAF_W: usize = 13; // 26 bytes per leaf in QY8 REFER002/POINT*.DAT

#[derive(Debug, Clone)]
pub struct EvFacility {
    pub flags: u8,
    pub lat_w: u16,
    pub lon_w: u16,
    pub xw: u16,
    pub y: u16,
    pub info_idx: u32,
    pub levels: Vec<u16>,
    pub detail: u16,
    pub name: Vec<u8>,
    pub address: Vec<u8>,
    pub arrival: u16,
    pub parking: u16,
}

#[derive(Debug, Clone)]
pub struct EvInfo {
    pub phone: Vec<u8>,
    pub extended: Vec<u8>,
    pub installed: Vec<u8>,
    pub limitation: Vec<u8>,
    pub capacity: Vec<u8>,
    pub plug: Vec<u8>,
    pub image: Vec<u8>,
}

#[derive(Debug, Clone)]
pub struct EvLeaf {
    pub fac_idx: u32,
    pub lat_w: u16,
    pub lon_w: u16,
    pub xw: u16,
    pub y: u16,
    pub detail: u16,
    pub w9: u16,
    pub w10: u16,
    pub w11: u16,
    pub w12: u16,
    pub name: Vec<u8>,
}

pub struct ParsedEv {
    pub prefix: Vec<u8>,
    pub df: Vec<u8>,
    pub nb_hdr: Vec<u8>,
    pub facs: Vec<Vec<u8>>,
    pub infs: Vec<Vec<u8>>,
    pub leaves: Vec<EvLeaf>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct EvStationInput {
    pub lat: f64,
    pub lon: f64,
    #[serde(default)]
    pub quick: i64,
    #[serde(default)]
    pub normal: i64,
    #[serde(default)]
    pub name: Option<String>,
    #[serde(default)]
    pub street: Option<String>,
    #[serde(default)]
    pub housenumber: Option<String>,
    #[serde(default)]
    pub phone: Option<String>,
}

pub fn encode_ev_facility(f: &EvFacility) -> Result<Vec<u8>> {
    let nm = even_bytes(&f.name);
    let ad = even_bytes(&f.address);
    let mut body = Vec::with_capacity(32 + 2 * f.levels.len() + nm.len() + ad.len());
    body.extend_from_slice(&f.lat_w.to_be_bytes());
    body.extend_from_slice(&f.lon_w.to_be_bytes());
    body.extend_from_slice(&f.xw.to_be_bytes());
    body.extend_from_slice(&f.y.to_be_bytes());
    body.extend_from_slice(&0u16.to_be_bytes());
    body.extend_from_slice(&f.info_idx.to_be_bytes());
    body.extend_from_slice(&[
        f.levels.len() as u8,
        1,
        1,
        1,
        (nm.len() / 2) as u8,
        (ad.len() / 2) as u8,
        1,
        1,
    ]);
    for &lv in &f.levels {
        body.extend_from_slice(&lv.to_be_bytes());
    }
    body.extend_from_slice(&EV_CATEGORY.to_be_bytes());
    body.extend_from_slice(&0xFFFFu16.to_be_bytes());
    body.extend_from_slice(&f.detail.to_be_bytes());
    body.extend_from_slice(&nm);
    body.extend_from_slice(&ad);
    body.extend_from_slice(&f.arrival.to_be_bytes());
    body.extend_from_slice(&f.parking.to_be_bytes());
    let total = 2 + body.len();
    if total % 2 != 0 || (total / 2) >= 0x400 {
        bail!("invalid EV facility record size: {}", total);
    }
    let mut out = Vec::with_capacity(total);
    let w0 = ((f.flags as u16) << 11) | ((total / 2) as u16);
    out.extend_from_slice(&w0.to_be_bytes());
    out.extend_from_slice(&body);
    Ok(out)
}

pub fn parse_ev_facility(rec: &[u8]) -> Result<EvFacility> {
    if rec.len() < 24 {
        bail!("EV facility record too short");
    }
    let w0 = u16be(rec, 0);
    let lat_w = u16be(rec, 2);
    let lon_w = u16be(rec, 4);
    let xw = u16be(rec, 6);
    let y = u16be(rec, 8);
    let info_idx = u32be(rec, 12);
    let nl = rec[16] as usize;
    let nm_w = rec[20] as usize;
    let ad_w = rec[21] as usize;
    if (rec[17], rec[18], rec[19], rec[22], rec[23]) != (1, 1, 1, 1, 1) {
        bail!("unexpected EV facility field widths");
    }
    let mut o = 24;
    let mut levels = Vec::with_capacity(nl);
    for _ in 0..nl {
        levels.push(u16be(rec, o));
        o += 2;
    }
    let cat = u16be(rec, o);
    let sub = u16be(rec, o + 2);
    let detail = u16be(rec, o + 4);
    if (cat, sub) != (EV_CATEGORY, 0xFFFF) {
        bail!("unexpected EV category/sub: {:#x}/{:#x}", cat, sub);
    }
    o += 6;
    let name = strip_pad(&rec[o..o + 2 * nm_w]);
    o += 2 * nm_w;
    let address = strip_pad(&rec[o..o + 2 * ad_w]);
    o += 2 * ad_w;
    let arrival = u16be(rec, o);
    let parking = u16be(rec, o + 2);
    if o + 4 != rec.len() {
        bail!("EV facility trailing bytes: {} != {}", o + 4, rec.len());
    }
    Ok(EvFacility {
        flags: (w0 >> 11) as u8,
        lat_w,
        lon_w,
        xw,
        y,
        info_idx,
        levels,
        detail,
        name,
        address,
        arrival,
        parking,
    })
}

pub fn encode_ev_info(info: &EvInfo) -> Vec<u8> {
    let fields = [
        even_bytes(&info.phone),
        even_bytes(&info.extended),
        even_bytes(&info.installed),
        even_bytes(&info.limitation),
        even_bytes(&info.capacity),
        even_bytes(&info.plug),
        even_bytes(&info.image),
    ];
    let body_len: usize = 8 + fields.iter().map(|f| f.len()).sum::<usize>();
    let total = 2 + body_len;
    let mut out = Vec::with_capacity(total);
    out.extend_from_slice(&((total / 2) as u16).to_be_bytes());
    for f in &fields {
        out.push((f.len() / 2) as u8);
    }
    out.push(0xFF);
    for f in &fields {
        out.extend_from_slice(f);
    }
    out
}

pub fn parse_ev_info(rec: &[u8]) -> Result<EvInfo> {
    if rec.len() < 10 || (u16be(rec, 0) as usize) * 2 != rec.len() || rec[9] != 0xFF {
        bail!("invalid EV info record header");
    }
    let mut o = 10;
    let mut take = |idx: usize, strip: bool| -> Vec<u8> {
        let len = rec[idx] as usize * 2;
        let slice = &rec[o..o + len];
        o += len;
        if strip {
            strip_pad(slice)
        } else {
            slice.to_vec()
        }
    };
    let info = EvInfo {
        phone: take(2, true),
        extended: take(3, true),
        installed: take(4, true),
        limitation: take(5, true),
        capacity: take(6, false),
        plug: take(7, false),
        image: take(8, false),
    };
    if o != rec.len() {
        bail!("EV info trailing bytes");
    }
    Ok(info)
}

pub fn encode_ev_plug(quick: i64, normal: i64) -> Vec<u8> {
    let mut pairs: Vec<(u16, u16)> = Vec::new();
    if quick > 0 {
        pairs.push((0x0601, quick.min(99) as u16));
    }
    if normal > 0 {
        pairs.push((0x8694, normal.min(99) as u16));
    }
    if pairs.is_empty() {
        pairs.push((0x8694, 1));
    }
    let mut out = Vec::with_capacity(4 + 4 * pairs.len());
    out.extend_from_slice(&(pairs.len() as u16).to_be_bytes());
    for (code, qty) in pairs {
        out.extend_from_slice(&code.to_be_bytes());
        out.extend_from_slice(&qty.to_be_bytes());
    }
    out.extend_from_slice(&[0u8, 0u8]);
    out
}

enum NbEntry {
    Internal { la: u16, lo: u16, child: usize },
    Leaf(Vec<u8>),
}

struct NbBlock {
    entries: Vec<NbEntry>,
    parent: Option<usize>,
    width: usize,
}

pub fn build_ev_nearby(items: &[EvLeaf]) -> (Vec<u8>, usize) {
    let mut tree: BTreeMap<(u16, u16), BTreeMap<(u16, u16), BTreeMap<(u16, u16), Vec<&EvLeaf>>>> =
        BTreeMap::new();
    for it in items {
        tree.entry((it.lat_w & L1_MASK, it.lon_w & L1_MASK))
            .or_default()
            .entry((it.lat_w & L2_MASK, it.lon_w & L2_MASK))
            .or_default()
            .entry((it.lat_w, it.lon_w))
            .or_default()
            .push(it);
    }

    let mut blocks: Vec<NbBlock> = Vec::new();
    let add_internal = |blocks: &mut Vec<NbBlock>, parent: Option<usize>| -> usize {
        let id = blocks.len();
        blocks.push(NbBlock {
            entries: Vec::new(),
            parent,
            width: 16,
        });
        id
    };

    let l1 = add_internal(&mut blocks, None);
    let nl1 = tree.len();
    for (k1, m2) in tree {
        let l2 = add_internal(&mut blocks, Some(l1));
        blocks[l1].entries.push(NbEntry::Internal {
            la: k1.0,
            lo: k1.1,
            child: l2,
        });
        for (k2, m3) in m2 {
            let l3 = add_internal(&mut blocks, Some(l2));
            blocks[l2].entries.push(NbEntry::Internal {
                la: k2.0,
                lo: k2.1,
                child: l3,
            });
            for (k3, mut grp) in m3 {
                grp.sort_by(|a, b| {
                    (a.xw & 0x7FF, a.y & 0x7FF, &a.name, a.fac_idx).cmp(&(
                        b.xw & 0x7FF,
                        b.y & 0x7FF,
                        &b.name,
                        b.fac_idx,
                    ))
                });
                let mut entries = Vec::with_capacity(grp.len());
                for t in grp {
                    let mut rec = Vec::with_capacity(2 * EV_LEAF_W);
                    rec.extend_from_slice(&(EV_LEAF_W as u16).to_be_bytes());
                    rec.extend_from_slice(&t.fac_idx.to_be_bytes());
                    rec.extend_from_slice(&0u16.to_be_bytes());
                    rec.extend_from_slice(&0u16.to_be_bytes());
                    rec.extend_from_slice(&0x0119u16.to_be_bytes());
                    let xp = ((EV_LANG >> 5) << 15) | (t.xw & 0x7FFF);
                    let yp = ((EV_LANG & 0x1F) << 11) | (t.y & 0x7FF);
                    rec.extend_from_slice(&xp.to_be_bytes());
                    rec.extend_from_slice(&yp.to_be_bytes());
                    rec.extend_from_slice(&t.detail.to_be_bytes());
                    rec.extend_from_slice(&t.w9.to_be_bytes());
                    rec.extend_from_slice(&t.w10.to_be_bytes());
                    rec.extend_from_slice(&t.w11.to_be_bytes());
                    rec.extend_from_slice(&t.w12.to_be_bytes());
                    entries.push(NbEntry::Leaf(rec));
                }
                let lid = blocks.len();
                blocks.push(NbBlock {
                    entries,
                    parent: Some(l3),
                    width: 2 * EV_LEAF_W,
                });
                blocks[l3].entries.push(NbEntry::Internal {
                    la: k3.0,
                    lo: k3.1,
                    child: lid,
                });
            }
        }
    }

    let mut at = Vec::with_capacity(blocks.len());
    let mut pos = 0usize;
    for b in &blocks {
        at.push(pos);
        let sz = b.width * b.entries.len() + 10;
        let rem = sz % ALIGN;
        pos += sz + if rem != 0 { ALIGN - rem } else { 0 };
    }

    let mut out = Vec::with_capacity(pos);
    for b in &blocks {
        for e in &b.entries {
            match e {
                NbEntry::Internal { la, lo, child } => {
                    let cb = &blocks[*child];
                    let sz_w = ((cb.width / 2) * cb.entries.len() + 5) as u16;
                    out.extend_from_slice(&8u16.to_be_bytes());
                    out.extend_from_slice(&((at[*child] / 2) as u32).to_be_bytes());
                    out.extend_from_slice(&sz_w.to_be_bytes());
                    out.extend_from_slice(&la.to_be_bytes());
                    out.extend_from_slice(&lo.to_be_bytes());
                    out.extend_from_slice(&0u16.to_be_bytes());
                    out.extend_from_slice(&0u16.to_be_bytes());
                }
                NbEntry::Leaf(raw) => out.extend_from_slice(raw),
            }
        }
        let parent_ptr = match b.parent {
            None => 0xFFFF_FFFFu32,
            Some(p) => (at[p] / 2) as u32,
        };
        out.extend_from_slice(&5u16.to_be_bytes());
        out.extend_from_slice(&0xFFFFu16.to_be_bytes());
        out.extend_from_slice(&0xFFFFu16.to_be_bytes());
        out.extend_from_slice(&parent_ptr.to_be_bytes());
        pad_align(&mut out, ALIGN);
    }
    (out, nl1)
}

pub fn read_ev_qy8(raw: &[u8]) -> Result<ParsedEv> {
    let df_off = unaddr(u32be(raw, 0x800 + 6 * 7));
    let df = raw[df_off..df_off + 0x300].to_vec();
    let fac_base = unaddr(u32be(&df, 0x24));
    let fac_tail = unaddr(u32be(&df, 0x226));
    let inf_base = unaddr(u32be(&df, 0x128));
    let inf_tail = unaddr(u32be(&df, 0x242));
    let facs = read_frame_blocks(raw, fac_base, fac_tail)?;
    let infs = read_frame_blocks(raw, inf_base, inf_tail)?;

    let nb_hdr_off = unaddr(u32be(raw, 0x800 + 6 * 15));
    let nb_hdr = raw[nb_hdr_off..nb_hdr_off + ALIGN].to_vec();
    let nb_base = unaddr(u32be(&nb_hdr, 2));
    let nl1 = (u16be(&nb_hdr, 0x0E) as usize - 5) / 8;

    fn walk_nb(
        raw: &[u8],
        nb_base: usize,
        off: usize,
        n: usize,
        depth: usize,
        leaves: &mut Vec<EvLeaf>,
    ) {
        for i in 0..n {
            let eo = off + 16 * i;
            let child_w = u32be(raw, eo + 2) as usize;
            let sz_w = u16be(raw, eo + 6) as usize;
            let lat_w = u16be(raw, eo + 8);
            let lon_w = u16be(raw, eo + 10);
            let child = nb_base + 2 * child_w;
            if depth < 3 {
                walk_nb(raw, nb_base, child, (sz_w - 5) / 8, depth + 1, leaves);
            } else {
                let cnt = (sz_w - 5) / EV_LEAF_W;
                for j in 0..cnt {
                    let lo = child + 2 * EV_LEAF_W * j;
                    leaves.push(EvLeaf {
                        fac_idx: u32be(raw, lo + 2),
                        lat_w,
                        lon_w,
                        xw: u16be(raw, lo + 12) & 0x7FFF,
                        y: u16be(raw, lo + 14) & 0x7FF,
                        detail: u16be(raw, lo + 16),
                        w9: u16be(raw, lo + 18),
                        w10: u16be(raw, lo + 20),
                        w11: u16be(raw, lo + 22),
                        w12: u16be(raw, lo + 24),
                        name: Vec::new(),
                    });
                }
            }
        }
    }

    let mut leaves = Vec::new();
    walk_nb(raw, nb_base, nb_base, nl1, 1, &mut leaves);
    Ok(ParsedEv {
        prefix: raw[..0x1000].to_vec(),
        df,
        nb_hdr,
        facs,
        infs,
        leaves,
    })
}

pub fn assemble_ev_qy8(
    prefix: &[u8],
    df_tmpl: &[u8],
    nb_hdr_tmpl: &[u8],
    fac_recs: &[Vec<u8>],
    inf_recs: &[Vec<u8>],
    nb_items: &[EvLeaf],
) -> Result<Vec<u8>> {
    let mut out = Vec::with_capacity(0x10000);
    out.extend_from_slice(prefix);
    let dfr = out.len();
    if dfr != 0x1000 {
        bail!("expected EV def region at 0x1000, got {:#x}", dfr);
    }
    out.extend_from_slice(df_tmpl);

    let fac_off = out.len();
    let (fac_blob, fac_blocks) = pack_frame(fac_recs, EV_FAC_PER);
    out.extend_from_slice(&fac_blob);
    pad_align(&mut out, ALIGN);

    let inf_off = out.len();
    let (inf_blob, inf_blocks) = pack_frame(inf_recs, EV_INF_PER);
    out.extend_from_slice(&inf_blob);
    pad_align(&mut out, ALIGN);

    let fac_tail_off = out.len();
    out.extend_from_slice(&tail_table(&fac_blocks, EV_FAC_PER as u16));
    pad_align(&mut out, ALIGN);

    let inf_tail_off = out.len();
    out.extend_from_slice(&tail_table(&inf_blocks, EV_INF_PER as u16));
    pad_align(&mut out, ALIGN);

    let nb_hdr_off = out.len();
    let nb_tree_off = nb_hdr_off + ALIGN;
    let (tree_bytes, nl1) = build_ev_nearby(nb_items);
    let mut nb_hdr = nb_hdr_tmpl.to_vec();
    put_u32be(&mut nb_hdr, 2, addr(nb_tree_off)?);
    put_u32be(&mut nb_hdr, 6, (tree_bytes.len() / 2) as u32);
    put_u16be(&mut nb_hdr, 0x0E, (8 * nl1 + 5) as u16);
    put_u16be(&mut nb_hdr, 0x10, 0x8C00);
    put_u16be(&mut nb_hdr, 0x12, EV_LEAF_W as u16);
    out.extend_from_slice(&nb_hdr);
    out.extend_from_slice(&tree_bytes);

    put_u32be(&mut out, 0x800 + 6 * 7, addr(dfr)?);
    put_u16be(&mut out, 0x800 + 6 * 7 + 4, 3);
    put_u32be(&mut out, 0x800 + 6 * 15, addr(nb_hdr_off)?);
    put_u16be(&mut out, 0x800 + 6 * 15 + 4, 1);
    put_u32be(&mut out, dfr + 0x24, addr(fac_off)?);
    put_u32be(&mut out, dfr + 0x28, (fac_blob.len() / 2) as u32);
    put_u32be(&mut out, dfr + 0x128, addr(inf_off)?);
    put_u32be(&mut out, dfr + 0x12C, (inf_blob.len() / 2) as u32);
    put_u32be(&mut out, dfr + 0x226, addr(fac_tail_off)?);
    put_u32be(&mut out, dfr + 0x242, addr(inf_tail_off)?);
    let max_fac_w = fac_recs.iter().map(|r| r.len() / 2).max().unwrap_or(0) as u16;
    put_u16be(&mut out, dfr + 0x30, max_fac_w);
    Ok(out)
}

pub fn update_coord001_bbox(coord_raw: &[u8], ordinal: u32, fac_recs: &[Vec<u8>]) -> Result<Vec<u8>> {
    let mut out = coord_raw.to_vec();
    let n_co = u16be(&out, 0x1004) as usize;
    let target_bit = ordinal - 1;
    if fac_recs.is_empty() {
        return Ok(out);
    }
    let mut min_lat = u16::MAX;
    let mut min_lon = u16::MAX;
    let mut max_lat = 0u16;
    let mut max_lon = 0u16;
    for r in fac_recs {
        let la = u16be(r, 2);
        let lo = u16be(r, 4);
        min_lat = min_lat.min(la);
        min_lon = min_lon.min(lo);
        max_lat = max_lat.max(la);
        max_lon = max_lon.max(lo);
    }
    let shift = 79 - target_bit;
    let byte_off = 9 - (shift / 8) as usize;
    let bit_mask = 1u8 << (shift % 8);
    for i in 0..n_co {
        let o = 0x100A + i * 18;
        if out[o + byte_off] & bit_mask != 0 {
            put_u16be(&mut out, o + 10, min_lat);
            put_u16be(&mut out, o + 12, min_lon);
            put_u16be(&mut out, o + 14, max_lat);
            put_u16be(&mut out, o + 16, max_lon);
            return Ok(out);
        }
    }
    bail!("ordinal {} not found in COORD001.DAT", ordinal);
}

pub fn cmd_ev_check(stock_ev: &Path) -> Result<()> {
    let raw = fs::read(stock_ev).with_context(|| format!("reading {:?}", stock_ev))?;
    let parsed = read_ev_qy8(&raw)?;
    let mut re_facs = Vec::with_capacity(parsed.facs.len());
    let mut parsed_facs = Vec::with_capacity(parsed.facs.len());
    for r in &parsed.facs {
        let f = parse_ev_facility(r)?;
        re_facs.push(encode_ev_facility(&f)?);
        parsed_facs.push(f);
    }
    if re_facs != parsed.facs {
        bail!("EV FACILITY round-trip mismatch");
    }
    let mut re_infs = Vec::with_capacity(parsed.infs.len());
    for r in &parsed.infs {
        let info = parse_ev_info(r)?;
        re_infs.push(encode_ev_info(&info));
    }
    if re_infs != parsed.infs {
        bail!("EV INFORMATION round-trip mismatch");
    }
    let nb_items: Vec<EvLeaf> = parsed
        .leaves
        .iter()
        .map(|lf| {
            let mut c = lf.clone();
            c.name = parsed_facs[lf.fac_idx as usize].name.clone();
            c
        })
        .collect();
    let rebuilt = assemble_ev_qy8(
        &parsed.prefix,
        &parsed.df,
        &parsed.nb_hdr,
        &re_facs,
        &re_infs,
        &nb_items,
    )?;
    let reparsed = read_ev_qy8(&rebuilt)?;
    if reparsed.facs.len() != parsed.facs.len()
        || reparsed.infs.len() != parsed.infs.len()
        || reparsed.leaves.len() != parsed.leaves.len()
    {
        bail!("EV reparse count mismatch");
    }
    println!(
        "EV ROUNDTRIP OK: facs={} infs={} leaves={} size={} B (stock={} B)",
        parsed.facs.len(),
        parsed.infs.len(),
        reparsed.leaves.len(),
        rebuilt.len(),
        raw.len()
    );
    Ok(())
}

fn truncate_utf8(s: &str, max_bytes: usize) -> Vec<u8> {
    let b = s.as_bytes();
    if b.len() <= max_bytes {
        return b.to_vec();
    }
    let mut end = max_bytes;
    while end > 0 && !s.is_char_boundary(end) {
        end -= 1;
    }
    b[..end].to_vec()
}

pub fn build_ev_from_stations(
    stock_ev_raw: &[u8],
    stock_coord_raw: &[u8],
    ladders: &SpatialLadder,
    stations: &[EvStationInput],
    boundary: Option<&crate::clarion::Boundary>,
    bbox: (f64, f64, f64, f64),
    country_num: u16,
    out_dir: &Path,
) -> Result<(usize, usize, usize, usize)> {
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
    let stock_ev = read_ev_qy8(stock_ev_raw)?;
    let old_facs: Vec<EvFacility> = stock_ev
        .facs
        .iter()
        .map(|r| parse_ev_facility(r))
        .collect::<Result<_>>()?;
    let old_infs: Vec<EvInfo> = stock_ev
        .infs
        .iter()
        .map(|r| parse_ev_info(r))
        .collect::<Result<_>>()?;

    let mut fac_recs = Vec::new();
    let mut inf_recs = Vec::new();
    let mut nb_items = Vec::new();

    // Keep stock stations outside the updated area (polygon boundary when available, else bbox)
    let mut kept_outside = 0usize;
    for f in &old_facs {
        let (la, lo) = parcel_latlon(f.lat_w, f.lon_w, f.xw, f.y);
        if !inside(lo, la) {
            let new_idx = fac_recs.len() as u32;
            let inf = &old_infs[f.info_idx as usize];
            let inf_idx = inf_recs.len() as u32;
            let mut nf = f.clone();
            nf.info_idx = inf_idx;
            fac_recs.push(encode_ev_facility(&nf)?);
            inf_recs.push(encode_ev_info(inf));
            let has_q = inf.plug.windows(2).any(|w| w == [0x06, 0x01]);
            let has_n = inf
                .plug
                .windows(2)
                .any(|w| w == [0x86, 0x94] || w == [0x86, 0xFF]);
            let w10 = if has_q { 0x20 } else { 0 } | if has_n { 0x04 } else { 0 };
            nb_items.push(EvLeaf {
                fac_idx: new_idx,
                lat_w: f.lat_w,
                lon_w: f.lon_w,
                xw: f.xw,
                y: f.y,
                detail: f.detail,
                w9: 0x017F,
                w10,
                w11: 0xC000,
                w12: if has_q { 0x0020 } else { 0x0010 },
                name: f.name.clone(),
            });
            kept_outside += 1;
        }
    }

    let mut added = 0usize;
    for st in stations {
        let q = st.quick;
        let mut n = st.normal;
        if q == 0 && n == 0 {
            n = 1;
        }
        let detail = if q > 0 && n > 0 {
            0x0215
        } else if q > 0 {
            0x0205
        } else {
            0x0211
        };
        let nm_str = st
            .name
            .as_deref()
            .filter(|s| !s.trim().is_empty())
            .unwrap_or("POSTO DE CARREGAMENTO")
            .to_uppercase();
        let nm_b = truncate_utf8(nm_str.trim(), 46);
        let ad_b = match st.street.as_deref().filter(|s| !s.trim().is_empty()) {
            Some(street) => {
                let hn = st.housenumber.as_deref().unwrap_or("");
                truncate_utf8(format!("{}@{}", hn, street).to_uppercase().trim(), 46)
            }
            None => Vec::new(),
        };
        let (lat_w, lon_w, x, y) = parcel_point(st.lat, st.lon);
        let xw = 0x0800 | x;
        let mut lv = ladders.nearest(st.lat, st.lon);
        while lv.len() < 4 {
            lv.push(0xFFFF);
        }
        lv.truncate(4);
        let phone_b: Vec<u8> = st
            .phone
            .as_deref()
            .unwrap_or("")
            .bytes()
            .filter(|b| b.is_ascii())
            .take(24)
            .collect();
        let ext = if q > 0 && n > 0 {
            b"1 3;3 3;@;*;$12;&1;!;%;?;#".as_slice()
        } else if q > 0 {
            b"1 3;@;*;$12;&1;!;%;?;#".as_slice()
        } else {
            b"3 3;@;*;$12;&1;!;%;?;#".as_slice()
        };
        let new_idx = fac_recs.len() as u32;
        let inf_idx = inf_recs.len() as u32;
        fac_recs.push(encode_ev_facility(&EvFacility {
            flags: 0x0C,
            lat_w,
            lon_w,
            xw,
            y,
            info_idx: inf_idx,
            levels: lv,
            detail,
            name: nm_b.clone(),
            address: ad_b,
            arrival: 0,
            parking: 0,
        })?);
        inf_recs.push(encode_ev_info(&EvInfo {
            phone: phone_b,
            extended: ext.to_vec(),
            installed: nm_b.clone(),
            limitation: Vec::new(),
            capacity: vec![0, 0],
            plug: encode_ev_plug(q, n),
            image: vec![0, 0],
        }));
        let w10 = if q > 0 { 0x20 } else { 0 } | if n > 0 { 0x04 } else { 0 };
        nb_items.push(EvLeaf {
            fac_idx: new_idx,
            lat_w,
            lon_w,
            xw,
            y,
            detail,
            w9: 0x017F,
            w10,
            w11: 0xC000,
            w12: 0x0020,
            name: nm_b,
        });
        added += 1;
    }

    let out_bytes = assemble_ev_qy8(
        &stock_ev.prefix,
        &stock_ev.df,
        &stock_ev.nb_hdr,
        &fac_recs,
        &inf_recs,
        &nb_items,
    )?;
    let check = read_ev_qy8(&out_bytes)?;
    if check.facs.len() != fac_recs.len() || check.leaves.len() != nb_items.len() {
        bail!("EV readback verification failed");
    }
    let out_r2 = out_dir.join("REFER002");
    fs::create_dir_all(&out_r2)?;
    fs::write(out_r2.join(format!("POINT{:03}.DAT", country_num)), &out_bytes)?;
    let coord_out = update_coord001_bbox(stock_coord_raw, country_num.into(), &fac_recs)?;
    fs::write(out_r2.join("COORD001.DAT"), &coord_out)?;
    Ok((kept_outside, added, fac_recs.len(), out_bytes.len()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_ev_roundtrip() {
        let (lw, lo_w, x, y) = parcel_point(38.7223, -9.1393);
        let xw = 0x0800 | x;
        let f = EvFacility {
            flags: 0x0C,
            lat_w: lw,
            lon_w: lo_w,
            xw,
            y,
            info_idx: 0,
            levels: vec![26, 10, 6, 35],
            detail: 0x0215,
            name: b"POSTO LISBOA".to_vec(),
            address: b"10@AV DA LIBERDADE".to_vec(),
            arrival: 0,
            parking: 0,
        };
        let enc = encode_ev_facility(&f).unwrap();
        let pf = parse_ev_facility(&enc).unwrap();
        assert_eq!(pf.name, b"POSTO LISBOA");
        assert_eq!(pf.xw & 0x0800, 0x0800);

        let info = EvInfo {
            phone: b"+351210000000".to_vec(),
            extended: b"1 3;3 3;".to_vec(),
            installed: b"POSTO LISBOA".to_vec(),
            limitation: Vec::new(),
            capacity: vec![0, 0],
            plug: encode_ev_plug(1, 2),
            image: vec![0, 0],
        };
        let ie = encode_ev_info(&info);
        let pi = parse_ev_info(&ie).unwrap();
        assert_eq!(pi.phone, b"+351210000000");

        let pfx = vec![0u8; 0x1000];
        let df = vec![0u8; 0x300];
        let mut nb_hdr = vec![0u8; 0x100];
        nb_hdr[0..2].copy_from_slice(&[0xFF, 0xFF]);
        let leaf = EvLeaf {
            fac_idx: 0,
            lat_w: lw,
            lon_w: lo_w,
            xw,
            y,
            detail: 0x0215,
            w9: 0x017F,
            w10: 0x24,
            w11: 0xC000,
            w12: 0x20,
            name: b"POSTO LISBOA".to_vec(),
        };
        let bin = assemble_ev_qy8(&pfx, &df, &nb_hdr, &[enc.clone()], &[ie], &[leaf]).unwrap();
        let back = read_ev_qy8(&bin).unwrap();
        assert_eq!((back.facs.len(), back.infs.len(), back.leaves.len()), (1, 1, 1));
        assert_eq!(back.leaves[0].xw & 0x0800, 0x0800);

        let mut co = vec![0u8; 0x1300];
        put_u16be(&mut co, 0x1004, 1);
        let mask: u128 = 1u128 << (79 - 26);
        co[0x100A..0x1014].copy_from_slice(&mask.to_be_bytes()[6..16]);
        let co2 = update_coord001_bbox(&co, 27, &[enc]).unwrap();
        assert_eq!(
            (
                u16be(&co2, 0x1014),
                u16be(&co2, 0x1016),
                u16be(&co2, 0x1018),
                u16be(&co2, 0x101A)
            ),
            (lw, lo_w, lw, lo_w)
        );
    }

    #[test]
    fn test_ev_boundary_preserves_outside_polygon_inside_bbox() {
        // Two stock stations inside bbox (-10,38,-6,43); polygon only covers the west half (-10,-8)
        let (lw1, lo1, x1, y1) = parcel_point(39.0, -9.0); // inside polygon
        let (lw2, lo2, x2, y2) = parcel_point(39.0, -7.0); // inside bbox, outside polygon
        let mk_fac = |lw, lo, x, y, info_idx, nm: &[u8]| {
            encode_ev_facility(&EvFacility {
                flags: 0x0C, lat_w: lw, lon_w: lo, xw: 0x0800 | x, y,
                info_idx, levels: vec![26, 10, 6, 35], detail: 0x0215,
                name: nm.to_vec(), address: Vec::new(), arrival: 0, parking: 0,
            }).unwrap()
        };
        let f1 = mk_fac(lw1, lo1, x1, y1, 0, b"INSIDE");
        let f2 = mk_fac(lw2, lo2, x2, y2, 1, b"OUTSIDE");
        let inf = encode_ev_info(&EvInfo {
            phone: Vec::new(), extended: b"1 3;".to_vec(), installed: b"ST".to_vec(),
            limitation: Vec::new(), capacity: vec![0, 0], plug: encode_ev_plug(1, 0), image: vec![0, 0],
        });
        let mk_leaf = |idx, lw, lo, x, y, nm: &[u8]| EvLeaf {
            fac_idx: idx, lat_w: lw, lon_w: lo, xw: 0x0800 | x, y,
            detail: 0x0215, w9: 0x017F, w10: 0x20, w11: 0xC000, w12: 0x20, name: nm.to_vec(),
        };
        let pfx = vec![0u8; 0x1000];
        let df = vec![0u8; 0x300];
        let mut nb_hdr = vec![0u8; 0x100];
        nb_hdr[0..2].copy_from_slice(&[0xFF, 0xFF]);
        let ev_bin = assemble_ev_qy8(
            &pfx, &df, &nb_hdr, &[f1, f2], &[inf.clone(), inf],
            &[mk_leaf(0, lw1, lo1, x1, y1, b"INSIDE"), mk_leaf(1, lw2, lo2, x2, y2, b"OUTSIDE")],
        ).unwrap();
        let mut co = vec![0u8; 0x1300];
        put_u16be(&mut co, 0x1004, 1);
        let mask: u128 = 1u128 << (79 - 26);
        co[0x100A..0x1014].copy_from_slice(&mask.to_be_bytes()[6..16]);
        // WKB Polygon: (-10,38)->(-8,38)->(-8,43)->(-10,43)->(-10,38)
        let mut wkb = Vec::new();
        wkb.push(1u8); // LE
        wkb.extend_from_slice(&3u32.to_le_bytes()); // Polygon
        wkb.extend_from_slice(&1u32.to_le_bytes()); // 1 ring
        let pts = [(-10.0f64, 38.0f64), (-8.0, 38.0), (-8.0, 43.0), (-10.0, 43.0), (-10.0, 38.0)];
        wkb.extend_from_slice(&(pts.len() as u32).to_le_bytes());
        for (px, py) in pts {
            wkb.extend_from_slice(&px.to_le_bytes());
            wkb.extend_from_slice(&py.to_le_bytes());
        }
        let tmp = std::env::temp_dir().join(format!("qy8_ev_bnd_{}", std::process::id()));
        fs::create_dir_all(&tmp).unwrap();
        let wkb_path = tmp.join("poly.wkb");
        fs::write(&wkb_path, &wkb).unwrap();
        let bnd = crate::clarion::Boundary::from_wkb_file(&wkb_path).unwrap();
        let ladders = crate::clarion::SpatialLadder::from_pts(vec![(39.0, -9.0, vec![26, 10, 6, 35])]);
        let (kept, added, total, _) = build_ev_from_stations(
            &ev_bin, &co, &ladders, &[], Some(&bnd), (-10.0, 38.0, -6.0, 43.0), 27, &tmp,
        ).unwrap();
        let _ = fs::remove_dir_all(&tmp);
        assert_eq!((kept, added, total), (1, 0, 1));
    }
}
