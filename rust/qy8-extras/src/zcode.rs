// SPDX-License-Identifier: GPL-3.0-or-later
//! Native QY8 REFER001/ZCODE*.DAT (multi-record postcode merge) builder.

use crate::clarion::{
    addr, build_trie, pad_align, put_u16be, put_u32be, u16be, u32be, unaddr, unwrap_cmp,
    walk_trie, wrap_cmp, SpatialLadder, ALIGN,
};
use anyhow::{bail, Context, Result};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

pub const ZCODE_CR: usize = 12;
pub const ZCODE_KW: usize = 1;
pub const ZCODE_REC: usize = 16;
pub const ZCODE_REC_W: usize = 8;
pub const ZCODE_TRIE_AT: usize = 0x1100;

pub type ZcodeMap = BTreeMap<Vec<u8>, Vec<Vec<u16>>>;

pub fn norm_postcode(raw: &str) -> Vec<String> {
    let digits: String = raw.chars().filter(|c| c.is_ascii_digit()).collect();
    if digits.len() == 7 {
        vec![digits[..4].to_string(), digits]
    } else if digits.len() == 4 {
        vec![digits]
    } else {
        Vec::new()
    }
}

pub fn read_zcode_map(raw: &[u8]) -> Result<(Vec<u8>, ZcodeMap)> {
    let off = unaddr(u32be(raw, 0x1012));
    let keys = walk_trie(raw, ZCODE_TRIE_AT, ZCODE_CR, ZCODE_KW, ZCODE_REC_W);
    let mut mapping = ZcodeMap::new();
    for (k, idx, cnt) in keys {
        let mut lads = Vec::with_capacity(cnt);
        for j in 0..cnt {
            let o = off + (idx + j) * ZCODE_REC;
            let mut lv = Vec::with_capacity(7);
            for w in 0..7 {
                let v = u16be(raw, o + 2 * w);
                if v == 0xFFFF {
                    break;
                }
                lv.push(v);
            }
            lads.push(lv);
        }
        mapping.insert(k, lads);
    }
    Ok((raw[..ZCODE_TRIE_AT].to_vec(), mapping))
}

pub fn assemble_zcode_map(prefix: &[u8], mapping: &ZcodeMap) -> Result<Vec<u8>> {
    let mut keys: Vec<(Vec<u8>, usize, usize)> = Vec::with_capacity(mapping.len());
    let mut recs: Vec<u8> = Vec::with_capacity(mapping.len() * ZCODE_REC);

    for (k, raw_lads) in mapping {
        let unique: BTreeSet<&Vec<u16>> = raw_lads.iter().collect();
        if unique.is_empty() {
            continue;
        }
        keys.push((k.clone(), recs.len() / ZCODE_REC, unique.len()));
        for lv in unique {
            let mut rec = [0xFFu8; ZCODE_REC];
            for (i, &w) in lv.iter().take(7).enumerate() {
                put_u16be(&mut rec, 2 * i, w);
            }
            rec[ZCODE_REC - 2] = 0;
            rec[ZCODE_REC - 1] = 0;
            recs.extend_from_slice(&rec);
        }
    }

    let (node, first) = build_trie(&keys, ZCODE_CR, ZCODE_KW, ZCODE_REC_W);
    let mut out = Vec::with_capacity(prefix.len() + node.len() + recs.len() + 2 * ALIGN);
    out.extend_from_slice(prefix);
    out[0x1032] = (ZCODE_CR / 2) as u8;
    out[0x1033] = ZCODE_KW as u8;
    put_u32be(&mut out, 0x1006, (node.len() / 2) as u32);
    put_u16be(&mut out, 0x100E, first);
    put_u32be(&mut out, 0x1016, ((recs.len() / ZCODE_REC) * ZCODE_REC_W) as u32);
    put_u16be(&mut out, 0x101A, ZCODE_REC_W as u16);
    out.extend_from_slice(&node);
    pad_align(&mut out, ALIGN);
    let recs_off = out.len();
    put_u32be(&mut out, 0x1012, addr(recs_off)?);
    out.extend_from_slice(&recs);
    pad_align(&mut out, ALIGN);
    Ok(out)
}

pub fn cmd_zcode_check(stock_cmp: &Path, stock_ind: &Path) -> Result<()> {
    let cmp_b = fs::read(stock_cmp).with_context(|| format!("reading {:?}", stock_cmp))?;
    let ind_b = fs::read(stock_ind).with_context(|| format!("reading {:?}", stock_ind))?;
    let raw = unwrap_cmp(&cmp_b, &ind_b)?;
    let (prefix, mapping) = read_zcode_map(&raw)?;
    let n_recs: usize = mapping.values().map(|v| v.len()).sum();
    let rebuilt = assemble_zcode_map(&prefix, &mapping)?;
    let (_, m2) = read_zcode_map(&rebuilt)?;
    let mut norm_orig = ZcodeMap::new();
    for (k, v) in &mapping {
        let mut s = v.clone();
        s.sort();
        s.dedup();
        norm_orig.insert(k.clone(), s);
    }
    if m2 != norm_orig {
        bail!("ZCODE round-trip map mismatch");
    }
    println!(
        "ZCODE ROUNDTRIP OK: keys={} recs={} plain={} B (stock={} B)",
        mapping.len(),
        n_recs,
        rebuilt.len(),
        raw.len()
    );
    Ok(())
}

pub fn build_zcode_merge(
    stock_cmp_b: &[u8],
    stock_ind_b: &[u8],
    ladders: &SpatialLadder,
    found: &BTreeMap<String, (f64, f64)>,
    country_num: u16,
    out_dir: &Path,
) -> Result<(usize, usize, usize, usize, usize, usize)> {
    let raw = unwrap_cmp(stock_cmp_b, stock_ind_b)?;
    let (prefix, mut mapping) = read_zcode_map(&raw)?;
    let orig_keys = mapping.len();
    let orig_recs: usize = mapping.values().map(|v| v.len()).sum();

    let mut added_keys = 0usize;
    for (code, &(la, lo)) in found {
        let kb = code.as_bytes().to_vec();
        if !mapping.contains_key(&kb) {
            let mut lv = ladders.nearest(la, lo);
            lv.truncate(4);
            mapping.insert(kb, vec![lv]);
            added_keys += 1;
        }
    }

    let out_plain = assemble_zcode_map(&prefix, &mapping)?;
    let (_, m2) = read_zcode_map(&out_plain)?;
    if m2.len() != mapping.len() {
        bail!("ZCODE readback key mismatch: {} != {}", m2.len(), mapping.len());
    }
    let total_recs: usize = m2.values().map(|v| v.len()).sum();
    let (cmp_b, ind_b) = wrap_cmp(&out_plain);
    let out_r1 = out_dir.join("REFER001");
    fs::create_dir_all(&out_r1)?;
    fs::write(out_r1.join(format!("ZCODE{:03}.DAT.cmp", country_num)), &cmp_b)?;
    fs::write(out_r1.join(format!("ZCODE{:03}.DAT.ind", country_num)), &ind_b)?;
    Ok((orig_keys, orig_recs, added_keys, m2.len(), total_recs, cmp_b.len()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_zcode_roundtrip_and_norm() {
        assert_eq!(norm_postcode("1000-001"), vec!["1000", "1000001"]);
        assert_eq!(norm_postcode("4000"), vec!["4000"]);
        let pfx = vec![0u8; ZCODE_TRIE_AT];
        let mut map = ZcodeMap::new();
        map.insert(b"1000".to_vec(), vec![vec![26, 10, 6, 35], vec![26, 10, 6, 36]]);
        map.insert(b"1000001".to_vec(), vec![vec![26, 10, 6, 35]]);
        map.insert(b"4000".to_vec(), vec![vec![26, 13, 12, 1]]);
        let bin = assemble_zcode_map(&pfx, &map).unwrap();
        let (_, back) = read_zcode_map(&bin).unwrap();
        assert_eq!(back, map);
    }
}
