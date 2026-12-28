// SPDX-License-Identifier: GPL-3.0-or-later
//! Native QY8 REFER001/POINT*.DAT (POIs, settlements, ADM/category/subcategory/nearby
//! frames) builder and Portuguese OSM classifier.

use crate::clarion::{
    addr, build_trie, pack_frame, pad_align, parcel_latlon, parcel_point, put_u16be, put_u32be,
    read_frame_blocks, tail_table, u16be, u32be, unaddr, unwrap_cmp, wrap_cmp, Boundary,
    SpatialLadder, ALIGN, L1_MASK, L2_MASK,
};
use crate::tiles::{snap_facility, TileRecs};
use anyhow::{bail, Context, Result};
use rayon::prelude::*;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs;
use std::path::Path;
use unicode_normalization::UnicodeNormalization;

pub const REC: usize = 40;
pub const REC_W: usize = 20;
pub const DF_LEN: usize = 0x200;
pub const NAMES_PER_BLOCK: usize = 1000;
pub const INFO_PER_BLOCK: usize = 400;
pub const CAT_CR: usize = 14;
pub const CAT_KW: usize = 2;
pub const CAT_ENTRY: usize = 72;
pub const SUB_CR: usize = 12;
pub const SUB_KW: usize = 1;
pub const SUB_ENTRY: usize = 78;
pub const LANG_LOCAL: u16 = 63;
pub const SETTLEMENT: u16 = 31;

const ADM_CR: usize = 14;
const ADM_KW: usize = 2;
const ADM_REC_W: usize = 9;
const ADM_PER: usize = 2000;

#[derive(Debug, Clone)]
pub struct PoiInput {
    pub cat: u16,
    pub sub: u16,
    pub name: String,
    pub lat: f64,
    pub lon: f64,
}

#[derive(Debug, Clone)]
pub struct NameRecord {
    pub name: String,
    pub levels: Vec<u16>,
    pub nlevel: u8,
    pub category: u16,
    pub subcategory: u16,
    pub lat: u16,
    pub lon: u16,
    pub x: u16,
    pub y: u16,
    pub glat: u16,
    pub glon: u16,
    pub address: String,
    pub house: String,
    pub items: Vec<u8>,
    pub refs: Vec<(u8, u8, u16)>,
    pub tel_idx: Option<u32>,
    pub flags: u8,
}

pub struct ParsedPoint {
    pub prefix: Vec<u8>,
    pub df: Vec<u8>,
    pub cr: usize,
    pub kw: usize,
    pub area: u16,
    pub nlevel: u8,
    pub adm_lang: u16,
    pub names: Vec<Vec<u8>>,
    pub tels: Vec<Vec<u8>>,
}

// ---------------------------------------------------------------------------
// Portuguese POI classifier (matches tools/qy8_extras.py)
// ---------------------------------------------------------------------------

pub fn is_poi_tag_key(k: &str) -> bool {
    matches!(
        k,
        "amenity"
            | "tourism"
            | "shop"
            | "highway"
            | "leisure"
            | "historic"
            | "railway"
            | "aeroway"
            | "healthcare"
    )
}

fn fuel_brand(b: &str) -> u16 {
    let table: &[(&str, u16)] = &[
        ("GALP", 400),
        ("REPSOL", 400),
        ("PRIO", 400),
        ("CEPSA", 400),
        ("BP", 403),
        ("AUCHAN", 408),
        ("SHELL", 414),
        ("CARREFOUR", 417),
        ("TOTAL", 420),
        ("TOTALENERGIES", 420),
        ("E.LECLERC", 426),
        ("E. LECLERC", 426),
        ("INTERMARCHE", 446),
        ("INTERMARCHÉ", 446),
        ("ALVES BANDEIRA", 400),
        ("REDE ENERGIA", 400),
        ("PETROPRIX", 400),
        ("PLENOIL", 400),
    ];
    for &(nm, code) in table {
        if b == nm {
            return code;
        }
    }
    for &(nm, code) in table {
        if b.len() > nm.len() && b.starts_with(nm) && b.as_bytes()[nm.len()] == b' ' {
            return code;
        }
    }
    400
}

fn cuisine_code(c: &str) -> Option<u16> {
    Some(match c {
        "african" => 901,
        "american" | "steak_house" | "grill" | "bbq" => 902,
        "chinese" => 905,
        "burger" | "sandwich" | "kebab" | "chicken" => 906,
        "french" => 907,
        "german" => 908,
        "greek" => 909,
        "italian" | "pizza" => 910,
        "japanese" | "sushi" => 911,
        "indian" => 912,
        "international" => 913,
        "mexican" | "brazilian" => 914,
        "seafood" | "fish" => 915,
        "spanish" | "tapas" => 916,
        "turkish" => 918,
        "vegetarian" | "vegan" => 919,
        "vietnamese" | "thai" => 920,
        "asian" => 921,
        "portuguese" | "regional" => 923,
        _ => return None,
    })
}

fn hotel_chain(b: &str) -> u16 {
    let table: &[(&str, u16)] = &[
        ("BEST WESTERN", 3501),
        ("AC", 3502),
        ("COURTYARD", 3504),
        ("CROWNE PLAZA", 3505),
        ("HILTON", 3511),
        ("HOLIDAY INN", 3512),
        ("INTERCONTINENTAL", 3515),
        ("B&B", 3516),
        ("MARRIOTT", 3517),
        ("QUALITY INN", 3519),
        ("RADISSON", 3520),
        ("RAMADA", 3521),
        ("SHERATON", 3526),
        ("TRAVELODGE", 3528),
        ("IBIS", 3550),
        ("MERCURE", 3570),
        ("NOVOTEL", 3578),
        ("SOFITEL", 3601),
        ("HYATT", 3619),
    ];
    for &(nm, code) in table {
        if b == nm || (b.len() > nm.len() && b.starts_with(nm) && b.as_bytes()[nm.len()] == b' ') {
            return code;
        }
    }
    3500
}

pub fn classify_pt_poi(tags: &[(&str, &str)]) -> Option<(u16, u16)> {
    let get = |k: &str| -> &str {
        tags.iter().find(|&&(tk, _)| tk == k).map(|&(_, v)| v).unwrap_or("")
    };
    let a = get("amenity");
    let t = get("tourism");
    let s = get("shop");
    let h = get("highway");
    let l = get("leisure");
    if a == "fuel" {
        let raw = {
            let br = get("brand");
            if !br.is_empty() {
                br
            } else {
                let op = get("operator");
                if !op.is_empty() { op } else { get("name") }
            }
        };
        return Some((2, fuel_brand(raw.trim().to_uppercase().as_str())));
    }
    if a == "restaurant" || a == "cafe" {
        let c = get("cuisine")
            .split(';')
            .next()
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase();
        let def = if a == "restaurant" { 923 } else { 924 };
        return Some((6, cuisine_code(&c).unwrap_or(def)));
    }
    if a == "fast_food" {
        return Some((6, 906));
    }
    if matches!(t, "hotel" | "motel" | "guest_house" | "hostel") {
        let sub = hotel_chain(get("brand").trim().to_uppercase().as_str());
        return Some(if t == "hotel" || t == "motel" {
            (5, sub)
        } else {
            (76, 0xFFFF)
        });
    }
    if t == "information" {
        return Some((7, 0xFFFF));
    }
    if t == "museum" {
        return Some((8, 0xFFFF));
    }
    if matches!(t, "attraction" | "viewpoint" | "monument" | "castle") {
        return Some((41, 0xFFFF));
    }
    if matches!(
        get("historic"),
        "castle" | "monument" | "memorial" | "archaeological_site"
    ) {
        return Some((41, 0xFFFF));
    }
    if a == "hospital" || get("healthcare") == "hospital" {
        return Some((11, 0xFFFF));
    }
    if h == "rest_area" || h == "services" {
        return Some((30, 0xFFFF));
    }
    let am_cat = match a {
        "parking" | "parking_entrance" => Some(4),
        "tourist_info" => Some(7),
        "theatre" => Some(9),
        "hospital" => Some(11),
        "police" => Some(12),
        "townhall" => Some(13),
        "bank" => Some(14),
        "ferry_terminal" => Some(15),
        "community_centre" => Some(16),
        "university" | "college" => Some(22),
        "bus_station" => Some(26),
        "atm" => Some(34),
        "courthouse" => Some(39),
        "cinema" => Some(47),
        "nightclub" => Some(49),
        "school" | "kindergarten" => Some(51),
        "bar" | "pub" => Some(69),
        "clinic" | "doctors" | "dentist" => Some(70),
        "post_office" => Some(71),
        "pharmacy" => Some(72),
        "place_of_worship" => Some(73),
        "embassy" => Some(74),
        _ => None,
    };
    if let Some(c) = am_cat {
        return Some((c, 0xFFFF));
    }
    if s == "supermarket" || s == "convenience" {
        return Some((35, 0xFFFF));
    }
    if s == "mall" || s == "department_store" {
        return Some((20, 0xFFFF));
    }
    if s == "car" {
        return Some((43, 0xFFFF));
    }
    if s == "car_repair" {
        return Some((65, 0xFFFF));
    }
    if !s.is_empty() {
        return Some((78, 0xFFFF));
    }
    if get("railway") == "station" && !matches!(get("station"), "subway" | "light_rail") {
        return Some((24, 0xFFFF));
    }
    if get("aeroway") == "aerodrome" {
        return Some((25, 0xFFFF));
    }
    if l == "golf_course" {
        return Some((33, 0xFFFF));
    }
    if l == "marina" {
        return Some((37, 0xFFFF));
    }
    if matches!(l, "sports_centre" | "stadium" | "fitness_centre") {
        return Some((50, 0xFFFF));
    }
    None
}

// ---------------------------------------------------------------------------
// Name/data record codecs & stock POINT027 reader
// ---------------------------------------------------------------------------

pub fn parse_name_record(nr: &[u8]) -> Result<NameRecord> {
    if nr.len() < 28 {
        bail!("POINT name record too short: {}", nr.len());
    }
    let lat = u16be(nr, 2);
    let lon = u16be(nr, 4);
    let xw = u16be(nr, 6);
    let y = u16be(nr, 8);
    let has_geo = nr[10] >= 2;
    let (glat, glon, refs, mut o) = if has_geo {
        let nref = ((nr[10] as usize) * 2 - 4) / 4;
        let gl = u16be(nr, 12);
        let gn = u16be(nr, 14);
        let mut rs = Vec::with_capacity(nref);
        for i in 0..nref {
            let ro = 16 + 4 * i;
            rs.push((nr[ro], nr[ro + 1], u16be(nr, ro + 2)));
        }
        (gl, gn, rs, 16 + 4 * nref)
    } else {
        (lat, lon, Vec::new(), 12)
    };
    let items_len = nr[11] as usize * 2;
    let items = nr[o..o + items_len].to_vec();
    o += items_len;
    let tel_raw = u32be(nr, o);
    o += 4;
    let nlevel = nr[o];
    let nmlen = nr[o + 4] as usize * 2;
    let adlen = nr[o + 5] as usize * 2;
    o += 8;
    let mut levels = Vec::with_capacity(nlevel as usize);
    for _ in 0..nlevel {
        levels.push(u16be(nr, o));
        o += 2;
    }
    let category = u16be(nr, o);
    let subcategory = u16be(nr, o + 2);
    o += 4;
    let nm_end = nr[o..o + nmlen].iter().rposition(|&b| b != 0).map_or(0, |i| i + 1);
    let name = std::str::from_utf8(&nr[o..o + nm_end])
        .context("name UTF-8")?
        .to_string();
    o += nmlen;
    let ad_end = nr[o..o + adlen].iter().rposition(|&b| b != 0).map_or(0, |i| i + 1);
    let ad = std::str::from_utf8(&nr[o..o + ad_end])
        .context("address UTF-8")?
        .to_string();
    let (house, address) = match ad.split_once('@') {
        Some((h, a)) => (h.to_string(), a.to_string()),
        None => (String::new(), ad),
    };
    Ok(NameRecord {
        name,
        levels,
        nlevel,
        category,
        subcategory,
        lat,
        lon,
        x: xw & 0x7FF,
        y,
        glat,
        glon,
        address,
        house,
        items,
        refs,
        tel_idx: if tel_raw == 0xFFFF_FFFF { None } else { Some(tel_raw) },
        flags: nr[0] >> 3,
    })
}

pub fn encode_name_record(r: &NameRecord) -> Result<Vec<u8>> {
    if r.x >= 0x800 || r.y >= 0x800 {
        bail!("name_record x/y out of range: ({}, {})", r.x, r.y);
    }
    let mut nm = r.name.as_bytes().to_vec();
    if nm.len() % 2 != 0 {
        nm.push(0);
    }
    let mut ad = if r.address.is_empty() {
        Vec::new()
    } else {
        let mut v = format!("{}@{}", r.house, r.address).into_bytes();
        if v.len() % 2 != 0 {
            v.push(0);
        }
        v
    };
    let ref_len = r.refs.len() * 4;
    let mut body = Vec::with_capacity(32 + ref_len + r.items.len() + 2 * r.levels.len() + nm.len() + ad.len());
    body.extend_from_slice(&r.lat.to_be_bytes());
    body.extend_from_slice(&r.lon.to_be_bytes());
    body.extend_from_slice(&(0x800u16 | r.x).to_be_bytes());
    body.extend_from_slice(&r.y.to_be_bytes());
    if r.refs.is_empty() {
        body.push(0);
        body.push((r.items.len() / 2) as u8);
    } else {
        body.push(((4 + ref_len) / 2) as u8);
        body.push((r.items.len() / 2) as u8);
        body.extend_from_slice(&r.glat.to_be_bytes());
        body.extend_from_slice(&r.glon.to_be_bytes());
        for &(tag, fl, v) in &r.refs {
            body.push(tag);
            body.push(fl);
            body.extend_from_slice(&v.to_be_bytes());
        }
    }
    body.extend_from_slice(&r.items);
    match r.tel_idx {
        Some(ti) => body.extend_from_slice(&ti.to_be_bytes()),
        None => body.extend_from_slice(&0xFFFF_FFFFu32.to_be_bytes()),
    }
    body.extend_from_slice(&[
        r.nlevel,
        1,
        1,
        0,
        (nm.len() / 2) as u8,
        (ad.len() / 2) as u8,
        1,
        0xFF,
    ]);
    for &lv in &r.levels {
        body.extend_from_slice(&lv.to_be_bytes());
    }
    body.extend_from_slice(&r.category.to_be_bytes());
    body.extend_from_slice(&r.subcategory.to_be_bytes());
    body.extend_from_slice(&nm);
    body.append(&mut ad);
    body.extend_from_slice(&r.subcategory.to_be_bytes());
    let total = 2 + body.len();
    if total % 2 != 0 || total / 2 >= 0x800 {
        bail!("name_record too large: {}", total);
    }
    let mut out = Vec::with_capacity(total);
    let w0 = ((r.flags as u16) << 11) | ((total / 2) as u16);
    out.extend_from_slice(&w0.to_be_bytes());
    out.extend_from_slice(&body);
    Ok(out)
}

fn data_record(
    levels: &[u16],
    nlevel: u8,
    name_idx: u32,
    category: u16,
    subcategory: u16,
    lat: u16,
    lon: u16,
    x: u16,
    y: u16,
    lang: u16,
    flags: u16,
    data_id: u32,
) -> [u8; REC] {
    let mut out = [0u8; REC];
    for i in 0..6 {
        let v = if i < nlevel as usize {
            levels.get(i).copied().unwrap_or(0xFFFF)
        } else {
            0xFFFF
        };
        put_u16be(&mut out, 2 * i, v);
    }
    put_u16be(&mut out, 12, flags);
    put_u16be(&mut out, 14, category);
    put_u16be(&mut out, 16, subcategory);
    put_u16be(&mut out, 18, lat);
    put_u16be(&mut out, 20, lon);
    put_u16be(&mut out, 22, 0x800 | x);
    put_u16be(&mut out, 24, y);
    put_u16be(&mut out, 26, lang << 8);
    put_u32be(&mut out, 28, name_idx);
    put_u32be(&mut out, 32, data_id);
    out
}

pub fn read_point_qy8(d: &[u8]) -> Result<ParsedPoint> {
    let cr = d[0x1032] as usize * 2;
    let kw = d[0x1033] as usize;
    let recw = u16be(d, 0x101A) as usize;
    if recw == 0 {
        bail!("not an X08-03 (QY8) POINT file");
    }
    let area = u16be(d, 0x1040);
    let rec_off = unaddr(u32be(d, 0x1012));
    let nrec = u32be(d, 0x1016) as usize / recw;
    let rec_end = rec_off + nrec * REC;
    let nb = (rec_end + DF_LEN + ALIGN - 1) / ALIGN * ALIGN;
    let df = d[nb - DF_LEN..nb].to_vec();
    let nlevel = df[0x55];
    let name_tail = unaddr(u32be(&df, 0x14C));
    let names = read_frame_blocks(d, nb, name_tail)?;
    let tel_off = unaddr(u32be(&df, 0x106));
    let tel_tail = unaddr(u32be(&df, 0x168));
    let tels = read_frame_blocks(d, tel_off, tel_tail)?;
    // Auto-detect ADM language type from slot 287 (falls back to 8 when absent)
    let mut adm_lang = 8u16;
    let s287 = u32be(d, 0x800 + 6 * 287);
    if s287 != 0xFFFF_FFFF {
        let dfo = unaddr(s287);
        if dfo + 0xA0 <= d.len() {
            let a_raw = u32be(&d[dfo..], 0x24);
            let p_raw = u32be(&d[dfo..], 0x94);
            if a_raw != 0xFFFF_FFFF && p_raw != 0xFFFF_FFFF {
                if let Ok(adm_recs) = read_frame_blocks(d, unaddr(a_raw), unaddr(p_raw)) {
                    if let Some(rec) = adm_recs.first() {
                        if rec.len() >= 8 {
                            let lv_len = rec[2] as usize;
                            let loff = 6 + 2 * lv_len;
                            if loff + 2 <= rec.len() {
                                let detected = u16be(rec, loff);
                                if detected > 0 {
                                    adm_lang = detected;
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    Ok(ParsedPoint {
        prefix: d[..0x1100].to_vec(),
        df,
        cr,
        kw,
        area,
        nlevel,
        adm_lang,
        names,
        tels,
    })
}

pub fn cmd_poi_check(stock_cmp: &Path, stock_ind: &Path) -> Result<()> {
    let raw = unwrap_cmp(&fs::read(stock_cmp)?, &fs::read(stock_ind)?)?;
    let pt = read_point_qy8(&raw)?;
    let mut bad = 0usize;
    for nr in &pt.names {
        let p = parse_name_record(nr)?;
        let re = encode_name_record(&p)?;
        if re != *nr {
            bad += 1;
        }
    }
    if bad > 0 {
        bail!("POI name record round-trip failed on {} / {} records", bad, pt.names.len());
    }
    println!(
        "POI ROUNDTRIP OK: names={} tels={} kw={} cr={} nlevel={} area={} adm_lang={} plain={} B",
        pt.names.len(),
        pt.tels.len(),
        pt.kw,
        pt.cr,
        pt.nlevel,
        pt.area,
        pt.adm_lang,
        raw.len()
    );
    Ok(())
}

// ---------------------------------------------------------------------------
// ASCII word-key folding (guarantees narrow_key compatibility)
// ---------------------------------------------------------------------------

fn fold_ascii_upper(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for ch in s.nfd() {
        match ch {
            '\u{0300}'..='\u{036F}' => continue, // combining diacritics
            '-' | '\'' | '"' | '`' | '/' | '\\' | '.' | ',' | ':' | ';' | '(' | ')' | '[' | ']'
            | '{' | '}' | '&' | '+' | '!' | '?' | '_' | '–' | '—' | '’' | '‘' | '“' | '”' | '·'
            | '°' | 'ª' | 'º' => out.push(' '),
            'Œ' | 'œ' => out.push_str("OE"),
            'Æ' | 'æ' => out.push_str("AE"),
            'ß' => out.push_str("SS"),
            c if c.is_ascii() => out.push(c.to_ascii_uppercase()),
            _ => out.push(' '),
        }
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn ascii_word_keys(name: &str, kw: usize) -> Vec<(Vec<u8>, bool)> {
    let folded = fold_ascii_upper(name);
    if folded.is_empty() {
        return Vec::new();
    }
    let bytes = folded.as_bytes();
    let mut starts = vec![0usize];
    for i in 1..bytes.len() {
        if bytes[i - 1] == b' ' && bytes[i] != b' ' {
            starts.push(i);
        }
    }
    starts
        .into_iter()
        .map(|p| {
            let rem = &bytes[p..];
            let mut key = Vec::with_capacity(rem.len() * kw);
            for &b in rem {
                key.push(b);
                for _ in 1..kw {
                    key.push(0);
                }
            }
            (key, p > 0)
        })
        .collect()
}

#[inline]
fn bcd_u16(mut v: u16) -> u16 {
    let mut out = 0u16;
    let mut shift = 0u32;
    while v > 0 {
        out |= (v % 10) << shift;
        v /= 10;
        shift += 4;
    }
    out
}

fn max_name_field(names: &[Vec<u8>], idx: usize) -> u16 {
    names
        .iter()
        .map(|n| {
            let ref_end = if n[10] >= 2 { 16 + (n[10] as usize * 2 - 4) } else { 12 };
            let p = ref_end + n[11] as usize * 2 + 8;
            n[p + idx] as u16
        })
        .max()
        .unwrap_or(0)
}

// ---------------------------------------------------------------------------
// Frame builders: ADM (280/287), Category (15/278), Subcategory (279)
// ---------------------------------------------------------------------------

fn build_adm_frame(at: usize, area: u16, nlevel: u8, names: &[(String, Vec<u16>, u16)]) -> Result<(Vec<u8>, usize, usize)> {
    let mut keys: BTreeMap<Vec<u8>, Vec<(u32, bool)>> = BTreeMap::new();
    for (i, (nm, _lv, _lang)) in names.iter().enumerate() {
        for (k, later) in ascii_word_keys(nm, ADM_KW) {
            keys.entry(k).or_default().push((i as u32, later));
        }
    }
    let mut recs: Vec<u8> = Vec::new();
    let mut tkeys: Vec<(Vec<u8>, usize, usize)> = Vec::with_capacity(keys.len());
    for (k, mut hits) in keys {
        hits.sort_by_key(|&(i, later)| (later, i));
        tkeys.push((k, recs.len() / 18, hits.len()));
        for (i, later) in hits {
            let lv = &names[i as usize].1;
            let mut rec = [0u8; 18];
            for j in 0..6 {
                put_u16be(&mut rec, 2 * j, lv.get(j).copied().unwrap_or(0xFFFF));
            }
            put_u16be(&mut rec, 12, if later { 0x4000 } else { 0 });
            put_u16be(&mut rec, 14, 0);
            put_u16be(&mut rec, 16, i as u16);
            recs.extend_from_slice(&rec);
        }
    }
    let (node, first) = build_trie(&tkeys, ADM_CR, ADM_KW, ADM_REC_W);

    let nrecs: Vec<Vec<u8>> = names
        .iter()
        .map(|(nm, lv, lang)| {
            let mut nb = nm.as_bytes().to_vec();
            if nb.len() % 2 != 0 {
                nb.push(0);
            }
            let body_len = 4 + 2 * lv.len() + 2 + nb.len();
            let total = 2 + body_len;
            let mut out = Vec::with_capacity(total);
            out.extend_from_slice(&((total / 2) as u16).to_be_bytes());
            out.extend_from_slice(&[lv.len() as u8, 1, (nb.len() / 2) as u8, 0xFF]);
            for &w in lv {
                out.extend_from_slice(&w.to_be_bytes());
            }
            out.extend_from_slice(&lang.to_be_bytes());
            out.extend_from_slice(&nb);
            out
        })
        .collect();

    let mut h = [0u8; 0x100];
    h[0x00..0x02].copy_from_slice(&[0xFF, 0xFF]);
    h[0x10] = 0x4D;
    h[0x1B] = 0x09;
    h[0x30..0x32].copy_from_slice(&[0xFF, 0xFF]);
    h[0x39] = 0x02;
    h[0x3C..0x3E].copy_from_slice(&[0xFF, 0xFF]);
    put_u32be(&mut h, 0x02, addr(at + 0x100)?);
    put_u32be(&mut h, 0x06, (node.len() / 2) as u32);
    put_u16be(&mut h, 0x0E, first);
    h[0x32] = (ADM_CR / 2) as u8;
    h[0x33] = ADM_KW as u8;
    put_u16be(&mut h, 0x3A, area);

    let mut out = Vec::with_capacity(0x100 + node.len() + recs.len() + 0x10000);
    out.extend_from_slice(&h);
    out.extend_from_slice(&node);
    pad_align(&mut out, ALIGN);
    let rb = at + out.len();
    put_u32be(&mut out, 0x12, addr(rb)?);
    put_u32be(&mut out, 0x16, ((recs.len() / 18) * ADM_REC_W) as u32);
    out.extend_from_slice(&recs);
    pad_align(&mut out, ALIGN);
    let dfo = at + out.len();

    let (blob, blocks) = pack_frame(&nrecs, ADM_PER);
    let a_off = dfo + 0x100;
    let p_off = {
        let x = a_off + blob.len();
        x + (ALIGN - x % ALIGN) % ALIGN
    };
    let mut df = [0u8; 0x100];
    // Exact byte-for-byte copy of osm2clarion/tools/frames.py ADM_DF static rows
    df[0x00..0x10].copy_from_slice(&[0xFF, 0xFF, 0x00, 0x10, 0xFF, 0xFF, 0xFF, 0xFF, 0x00, 0x00, 0x00, 0x00, 0xFF, 0xFF, 0xFF, 0xFF]);
    df[0x20..0x24].copy_from_slice(&[0xFF, 0xFF, 0x00, 0x4A]);
    df[0x38..0x42].copy_from_slice(&[0x00, 0x11, 0x00, 0x03, 0x03, 0x00, b'A', b'D', b'M', 0x00]);
    df[0x42..0x5B].copy_from_slice(&[
        0x00, 0x1E, 0x00, 0x00, 0x00, 0x00, 0x80, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x09, 0x00, b'a', b'r', b'e', b'a', b' ', b'c', b'o', b'd', b'e',
    ]);
    df[0x5D] = 0x2D;
    df[0x61] = 0x01;
    df[0x62] = 0x80;
    df[0x69] = 0x01;
    df[0x6A] = 0x0D;
    df[0x6C..0x79].copy_from_slice(b"language type");
    df[0x7A..0x7C].copy_from_slice(&[0xFF, 0xFF]);
    df[0x80] = 0x60;
    df[0x87] = 0x02;
    df[0x88] = 0x09;
    df[0x8A..0x93].copy_from_slice(b"Area name");
    df[0xA6..0xAB].copy_from_slice(&[0x03, 0x00, b'A', b'D', b'M']);
    // Dynamic fields
    put_u32be(&mut df, 0x24, addr(a_off)?);
    put_u32be(&mut df, 0x28, (blob.len() / 2) as u32);
    put_u16be(&mut df, 0x30, nrecs.iter().map(|r| r.len() / 2).max().unwrap_or(0) as u16);
    df[0x47] = nlevel;
    df[0x7F] = nrecs.iter().map(|r| r[4]).max().unwrap_or(0);
    put_u32be(&mut df, 0x94, addr(p_off)?);
    put_u32be(&mut df, 0x98, ((4 + 12 * blocks.len()) / 2) as u32);
    put_u16be(&mut df, 0x9C, ADM_PER as u16);

    out.extend_from_slice(&df);
    out.extend_from_slice(&blob);
    pad_align(&mut out, ALIGN);
    let mut t = tail_table(&blocks, ADM_PER as u16);
    pad_align(&mut t, ALIGN);
    out.extend_from_slice(&t);
    Ok((out, at, dfo))
}

struct NbCatItem {
    name_idx: u32,
    cat: u16,
    sub: u16,
    la: u16,
    lo: u16,
    xw: u16,
    y: u16,
    lang: u16,
    name_key: String,
}

enum CatNbEntry {
    Internal { la: u16, lo: u16, child: usize },
    Leaf(Vec<u8>),
}
struct CatNbBlock {
    entries: Vec<CatNbEntry>,
    parent: Option<usize>,
}

fn build_cat_nearby(items: &[NbCatItem], has_sub: bool) -> (Vec<u8>, usize) {
    let mut t2: BTreeMap<(u16, u16), BTreeMap<(u16, u16), BTreeMap<(u16, u16), Vec<&NbCatItem>>>> =
        BTreeMap::new();
    for it in items {
        t2.entry((it.la & L1_MASK, it.lo & L1_MASK))
            .or_default()
            .entry((it.la & L2_MASK, it.lo & L2_MASK))
            .or_default()
            .entry((it.la, it.lo))
            .or_default()
            .push(it);
    }
    let nl1 = t2.len();
    let mut b2: Vec<CatNbBlock> = Vec::new();
    let add2 = |bs: &mut Vec<CatNbBlock>, parent: Option<usize>| -> usize {
        let id = bs.len();
        bs.push(CatNbBlock { entries: Vec::new(), parent });
        id
    };
    let rl1 = add2(&mut b2, None);
    for (k1, m2) in t2 {
        let rl2 = add2(&mut b2, Some(rl1));
        b2[rl1].entries.push(CatNbEntry::Internal { la: k1.0, lo: k1.1, child: rl2 });
        for (k2, m3) in m2 {
            let rl3 = add2(&mut b2, Some(rl2));
            b2[rl2].entries.push(CatNbEntry::Internal { la: k2.0, lo: k2.1, child: rl3 });
            for (k3, mut grp) in m3 {
                grp.sort_by(|a, b| {
                    let ca = bcd_u16(if a.sub != 0xFFFF { a.sub } else { a.cat });
                    let cb = bcd_u16(if b.sub != 0xFFFF { b.sub } else { b.cat });
                    (ca, a.y & 0x7FF, a.xw & 0x7FF, &a.name_key, a.lang, a.name_idx).cmp(&(
                        cb, b.y & 0x7FF, b.xw & 0x7FF, &b.name_key, b.lang, b.name_idx,
                    ))
                });
                let cat_code = grp[0].cat;
                let entries: Vec<CatNbEntry> = grp
                    .into_iter()
                    .map(|it| {
                        let code = bcd_u16(if it.sub != 0xFFFF { it.sub } else { it.cat });
                        let mut rec = [0u8; 16];
                        put_u16be(&mut rec, 0, 8);
                        put_u32be(&mut rec, 2, it.name_idx);
                        put_u16be(&mut rec, 10, code);
                        put_u16be(&mut rec, 12, ((it.lang >> 5) << 15) | (it.xw & 0x7FFF));
                        put_u16be(&mut rec, 14, ((it.lang & 0x1F) << 11) | (it.y & 0x7FF));
                        CatNbEntry::Leaf(rec.to_vec())
                    })
                    .collect();
                if has_sub {
                    let rl4 = add2(&mut b2, Some(rl3));
                    let lid = add2(&mut b2, Some(rl4));
                    b2[lid].entries = entries;
                    b2[rl4].entries.push(CatNbEntry::Internal { la: 0, lo: cat_code, child: lid });
                    b2[rl3].entries.push(CatNbEntry::Internal { la: k3.0, lo: k3.1, child: rl4 });
                } else {
                    let lid = add2(&mut b2, Some(rl3));
                    b2[lid].entries = entries;
                    b2[rl3].entries.push(CatNbEntry::Internal { la: k3.0, lo: k3.1, child: lid });
                }
            }
        }
    }
    let mut at = Vec::with_capacity(b2.len());
    let mut pos = 0usize;
    for b in &b2 {
        at.push(pos);
        let n = 16 * b.entries.len() + 10;
        pos += n + (ALIGN - n % ALIGN) % ALIGN;
    }
    let mut out = Vec::with_capacity(pos);
    for b in &b2 {
        for e in &b.entries {
            match e {
                CatNbEntry::Internal { la, lo, child } => {
                    let sz_w = (8 * b2[*child].entries.len() + 5) as u16;
                    out.extend_from_slice(&8u16.to_be_bytes());
                    out.extend_from_slice(&((at[*child] / 2) as u32).to_be_bytes());
                    out.extend_from_slice(&sz_w.to_be_bytes());
                    out.extend_from_slice(&la.to_be_bytes());
                    out.extend_from_slice(&lo.to_be_bytes());
                    out.extend_from_slice(&[0, 0, 0, 0]);
                }
                CatNbEntry::Leaf(raw) => out.extend_from_slice(raw),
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

fn narrow_key(u: &[u8], kw: usize) -> Vec<u8> {
    (0..u.len()).step_by(kw).map(|i| u[i]).collect()
}

fn select_subset(
    all_keys: &[(Vec<u8>, usize, usize)],
    all_recs: &[[u8; REC]],
    cs_of: &[(u16, u16)],
    pred: impl Fn((u16, u16)) -> bool,
) -> (Vec<(Vec<u8>, usize, usize)>, Vec<[u8; REC]>) {
    let mut keys = Vec::new();
    let mut recs = Vec::new();
    for (u, idx, cnt) in all_keys {
        let start = recs.len();
        for r in &all_recs[*idx..*idx + *cnt] {
            let ni = u32be(r, 28) as usize;
            if pred(cs_of[ni]) {
                recs.push(*r);
            }
        }
        let got = recs.len() - start;
        if got > 0 {
            keys.push((u.clone(), start, got));
        }
    }
    (keys, recs)
}

// ---------------------------------------------------------------------------
// Main POI builder
// ---------------------------------------------------------------------------

pub struct PoiBuildStats {
    pub total_names: usize,
    pub kept_outside: usize,
    pub settlements: usize,
    pub settlements_resnapped: usize,
    pub settlements_unsnapped: usize,
    pub osm_own: usize,
    pub osm_nbr: usize,
    pub skipped_no_road: usize,
    pub cats: usize,
    pub keys: usize,
    pub plain_bytes: usize,
    pub cmp_bytes: usize,
}

pub fn build_poi_with_data(
    stock_raw: &[u8],
    ladders: &SpatialLadder,
    extracted: &[PoiInput],
    tile_recs: &TileRecs,
    boundary: Option<&Boundary>,
    bbox: (f64, f64, f64, f64),
    adm_lang: u16,
    country_num: u16,
    out_dir: &Path,
) -> Result<PoiBuildStats> {
    let (lon0, lat0, lon1, lat1) = bbox;
    let pt = read_point_qy8(stock_raw)?;
    let inside = |lon: f64, lat: f64| -> bool {
        if !(lat0 <= lat && lat <= lat1 && lon0 <= lon && lon <= lon1) {
            return false;
        }
        match boundary {
            Some(b) => b.contains(lon, lat),
            None => true,
        }
    };

    let mut new_names: Vec<Vec<u8>> = Vec::with_capacity(pt.names.len() + extracted.len());
    let mut parsed_names: Vec<(String, Vec<u16>, u16, u16, u16, u16, u16, u16)> =
        Vec::with_capacity(pt.names.len() + extracted.len());
    let mut settlements = 0usize;
    let mut settlements_resnapped = 0usize;
    let mut settlements_unsnapped = 0usize;
    let mut kept_outside = 0usize;

    for nr in &pt.names {
        let mut p = parse_name_record(nr)?;
        let (sla, slo) = parcel_latlon(p.lat, p.lon, p.x, p.y);
        if p.category == SETTLEMENT {
            settlements += 1;
            let enc = if inside(slo, sla) {
                if let Some((refs, _fx, _fy, glat, glon)) =
                    snap_facility(tile_recs, p.lat, p.lon, p.x, p.y, sla, true)
                {
                    p.refs = refs;
                    p.glat = glat;
                    p.glon = glon;
                    settlements_resnapped += 1;
                    encode_name_record(&p)?
                } else {
                    settlements_unsnapped += 1;
                    nr.clone()
                }
            } else {
                nr.clone()
            };
            parsed_names.push((p.name, p.levels, p.category, p.subcategory, p.lat, p.lon, p.x, p.y));
            new_names.push(enc);
        } else if !inside(slo, sla) {
            kept_outside += 1;
            parsed_names.push((p.name, p.levels, p.category, p.subcategory, p.lat, p.lon, p.x, p.y));
            new_names.push(nr.clone());
        }
    }

    let mut hits: HashMap<Vec<u8>, Vec<(u16, u32, [u8; REC])>> = HashMap::new();
    for (idx, (nm, lv, cat, sub, la, lo, x, y)) in parsed_names.iter().enumerate() {
        for (u, later) in ascii_word_keys(nm, pt.kw) {
            let fl = if later { 0x4000 } else { 0 };
            hits.entry(u).or_default().push((
                fl,
                idx as u32,
                data_record(lv, pt.nlevel, idx as u32, *cat, *sub, *la, *lo, *x, *y, LANG_LOCAL, fl, (idx + 1) as u32),
            ));
        }
    }

    let mut osm_own = 0usize;
    let mut osm_nbr = 0usize;
    let mut skipped_no_road = 0usize;
    let mut next_id = new_names.len() as u32 + 1;

    for item in extracted {
        let (la, lo, mut x, mut y) = parcel_point(item.lat, item.lon);
        let Some((refs, fx, fy, glat, glon)) =
            snap_facility(tile_recs, la, lo, x, y, item.lat, true)
        else {
            skipped_no_road += 1;
            continue;
        };
        let item_keys = ascii_word_keys(&item.name, pt.kw);
        if item_keys.is_empty() {
            skipped_no_road += 1;
            continue;
        }
        if (glat, glon) == (la, lo) {
            x = fx;
            y = fy;
            osm_own += 1;
        } else {
            osm_nbr += 1;
        }
        let mut lv = ladders.nearest(item.lat, item.lon);
        lv.truncate(pt.nlevel as usize);
        while lv.len() < pt.nlevel as usize {
            lv.push(0xFFFF);
        }
        let idx = new_names.len() as u32;
        let rec_b = encode_name_record(&NameRecord {
            name: item.name.clone(),
            levels: lv.clone(),
            nlevel: pt.nlevel,
            category: item.cat,
            subcategory: item.sub,
            lat: la,
            lon: lo,
            x,
            y,
            glat,
            glon,
            address: String::new(),
            house: String::new(),
            items: Vec::new(),
            refs,
            tel_idx: None,
            flags: 0x0C,
        })?;
        for (u, later) in item_keys {
            let fl = if later { 0x4000 } else { 0 };
            hits.entry(u).or_default().push((
                fl,
                idx,
                data_record(&lv, pt.nlevel, idx, item.cat, item.sub, la, lo, x, y, LANG_LOCAL, fl, next_id),
            ));
        }
        parsed_names.push((item.name.clone(), lv, item.cat, item.sub, la, lo, x, y));
        new_names.push(rec_b);
        next_id += 1;
    }

    // Build main trie + flat 40-byte records
    let mut sorted_keys: Vec<Vec<u8>> = hits.keys().cloned().collect();
    sorted_keys.sort();
    let mut all_keys: Vec<(Vec<u8>, usize, usize)> = Vec::with_capacity(sorted_keys.len());
    let mut all_recs: Vec<[u8; REC]> = Vec::new();
    for u in sorted_keys {
        let mut hs = hits.remove(&u).unwrap();
        hs.sort_by_key(|&(fl, ni, _)| (fl, ni));
        let start = all_recs.len();
        let cnt = hs.len();
        for (_, _, r) in hs {
            all_recs.push(r);
        }
        all_keys.push((u, start, cnt));
    }

    let (node, first) = build_trie(&all_keys, pt.cr, pt.kw, REC_W);
    let mut out = Vec::with_capacity(0x1100 + node.len() + all_recs.len() * REC + 64 * 1024 * 1024);
    out.extend_from_slice(&pt.prefix);
    out[0x1032] = (pt.cr / 2) as u8;
    out[0x1033] = pt.kw as u8;
    put_u32be(&mut out, 0x1006, (node.len() / 2) as u32);
    put_u16be(&mut out, 0x100E, first);
    put_u32be(&mut out, 0x1016, (all_recs.len() * REC_W) as u32);
    put_u16be(&mut out, 0x101A, REC_W as u16);
    put_u16be(&mut out, 0x1040, pt.area);
    out.extend_from_slice(&node);
    pad_align(&mut out, ALIGN);
    let rb = out.len();
    put_u32be(&mut out, 0x1012, addr(rb)?);
    for r in &all_recs {
        out.extend_from_slice(r);
    }
    let nb = (out.len() + DF_LEN + ALIGN - 1) / ALIGN * ALIGN;
    out.resize(nb - DF_LEN, 0);

    let (ncmp, nblocks) = pack_frame(&new_names, NAMES_PER_BLOCK);
    let (tcmp, tblocks) = pack_frame(&pt.tels, INFO_PER_BLOCK);
    let ntail = tail_table(&nblocks, NAMES_PER_BLOCK as u16);
    let ttail = tail_table(&tblocks, INFO_PER_BLOCK as u16);
    let up = |x: usize| x + (ALIGN - x % ALIGN) % ALIGN;
    let tel_off = up(nb + ncmp.len());
    let p_off = up(tel_off + tcmp.len().max(1));
    let p2_off = up(p_off + ntail.len());
    let end = up(p2_off + ttail.len());

    let mut df = pt.df.clone();
    put_u32be(&mut df, 0x02E, addr(nb)?);
    put_u32be(&mut df, 0x032, nblocks.iter().map(|b| b.1).sum());
    put_u16be(&mut df, 0x03A, new_names.iter().map(|n| n.len() / 2).max().unwrap_or(0) as u16);
    df[0x055] = pt.nlevel;
    put_u16be(&mut df, 0x0B8, max_name_field(&new_names, 0));
    put_u16be(&mut df, 0x0D6, max_name_field(&new_names, 1));
    put_u32be(&mut df, 0x106, addr(tel_off)?);
    put_u32be(&mut df, 0x10A, tblocks.iter().map(|b| b.1).sum());
    put_u32be(&mut df, 0x10E, 0);
    put_u32be(&mut df, 0x14C, addr(p_off)?);
    put_u32be(&mut df, 0x150, ((4 + 12 * nblocks.len()) / 2) as u32);
    put_u16be(&mut df, 0x154, NAMES_PER_BLOCK as u16);
    put_u32be(&mut df, 0x168, addr(p2_off)?);
    put_u32be(&mut df, 0x16C, ((4 + 12 * tblocks.len()) / 2) as u32);
    put_u16be(&mut df, 0x170, INFO_PER_BLOCK as u16);
    out.extend_from_slice(&df);
    put_u32be(&mut out, 0x824 + 6, addr(nb - DF_LEN)?);
    put_u16be(&mut out, 0x824 + 10, (DF_LEN / ALIGN) as u16);
    for i in 8..300 {
        put_u32be(&mut out, 0x800 + i * 6, 0xFFFF_FFFF);
        put_u16be(&mut out, 0x800 + i * 6 + 4, 0);
    }

    out.extend_from_slice(&ncmp);
    out.resize(tel_off, 0);
    out.extend_from_slice(&tcmp);
    out.resize(p_off, 0);
    out.extend_from_slice(&ntail);
    out.resize(p2_off, 0);
    out.extend_from_slice(&ttail);
    out.resize(end, 0);

    // 1. ADM frame (slots 280 & 287); adm_lang == 0 means auto-detect from stock POINT
    let eff_lang = if adm_lang == 0 { pt.adm_lang } else { adm_lang };
    let mut adm_names = Vec::new();
    for (nm, lv, cat, _, _, _, _, _) in &parsed_names {
        if *cat == SETTLEMENT {
            adm_names.push((nm.clone(), lv.iter().copied().take(2).collect::<Vec<_>>(), eff_lang));
            adm_names.push((nm.clone(), lv.clone(), eff_lang));
        }
    }
    let at_adm = out.len();
    let (adm_blob, h_adm, dfo_adm) = build_adm_frame(at_adm, pt.area, pt.nlevel, &adm_names)?;
    out.extend_from_slice(&adm_blob);
    put_u32be(&mut out, 0x800 + 6 * 280, addr(h_adm)?);
    put_u16be(&mut out, 0x800 + 6 * 280 + 4, 1);
    put_u32be(&mut out, 0x800 + 6 * 287, addr(dfo_adm)?);
    put_u16be(&mut out, 0x800 + 6 * 287 + 4, 1);

    // 2. Category frames (slots 15 & 278)
    let cs_of: Vec<(u16, u16)> = parsed_names.iter().map(|x| (x.2, x.3)).collect();
    let cat_codes: Vec<u16> = cs_of
        .iter()
        .filter(|&&(c, _)| c != SETTLEMENT)
        .map(|&(c, _)| c)
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let sub_pairs: Vec<(u16, u16)> = cs_of
        .iter()
        .filter(|&&(c, s)| c != SETTLEMENT && s != 0xFFFF)
        .copied()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();

    if !cat_codes.is_empty() {
        pad_align(&mut out, ALIGN);
        let at_cat = out.len();
        let cat_groups: Vec<(u16, Vec<(Vec<u8>, usize, usize)>, Vec<[u8; REC]>)> = cat_codes
            .par_iter()
            .map(|&code| {
                let (ks, rs) = select_subset(&all_keys, &all_recs, &cs_of, |cs| cs.0 == code);
                (code, ks, rs)
            })
            .collect();
        let n = cat_groups.len();
        let t15_len = ALIGN * ((28 * n + ALIGN - 1) / ALIGN);
        let t278_len = ALIGN * ((CAT_ENTRY * n + ALIGN - 1) / ALIGN);
        let mut t15 = vec![0u8; t15_len];
        let mut near = Vec::new();
        let p_near = at_cat + t15_len;

        for (i, (code, _ks, rs)) in cat_groups.iter().enumerate() {
            let mut seen = BTreeSet::new();
            let mut items = Vec::new();
            let mut has_sub = false;
            for r in rs {
                let ni = u32be(r, 28) as usize;
                if seen.insert(ni) {
                    let sub = u16be(r, 16);
                    if sub != 0xFFFF {
                        has_sub = true;
                    }
                    items.push(NbCatItem {
                        name_idx: ni as u32,
                        cat: *code,
                        sub,
                        la: u16be(r, 18),
                        lo: u16be(r, 20),
                        xw: u16be(r, 22),
                        y: u16be(r, 24),
                        lang: (u16be(r, 26) >> 8),
                        name_key: fold_ascii_upper(&parsed_names[ni].0),
                    });
                }
            }
            let (nb_blob, nl1) = build_cat_nearby(&items, has_sub);
            let e_o = 28 * i;
            put_u16be(&mut t15, e_o, if i + 1 < n { ((28 * (i + 1)) / 2) as u16 } else { 0xFFFF });
            put_u32be(&mut t15, e_o + 2, addr(p_near + near.len())?);
            put_u32be(&mut t15, e_o + 6, (nb_blob.len() / 2) as u32);
            put_u16be(&mut t15, e_o + 14, (8 * nl1 + 5) as u16);
            put_u16be(&mut t15, e_o + 16, 0x8000);
            put_u16be(&mut t15, e_o + 18, 8);
            put_u16be(&mut t15, e_o + 20, i as u16);
            put_u16be(&mut t15, e_o + 24, 1);
            put_u16be(&mut t15, e_o + 26, *code);
            near.extend_from_slice(&nb_blob);
        }

        let at278 = p_near + near.len();
        let mut t278 = vec![0u8; t278_len];
        let mut body = Vec::new();
        let p_body = at278 + t278_len;
        let built_tries: Vec<(Vec<u8>, u16)> = cat_groups
            .par_iter()
            .map(|(_code, ks, _rs)| build_trie(ks, CAT_CR, CAT_KW, REC_W))
            .collect();
        let mut tries = Vec::with_capacity(n);
        for (node_b, f) in built_tries {
            tries.push((p_body + body.len(), node_b.len() / 2, f));
            body.extend_from_slice(&node_b);
            pad_align(&mut body, ALIGN);
        }
        for (i, (code, _ks, rs)) in cat_groups.iter().enumerate() {
            let rec_at = p_body + body.len();
            for r in rs {
                body.extend_from_slice(r);
            }
            pad_align(&mut body, ALIGN);
            let last = i + 1 == n;
            let eo = CAT_ENTRY * i;
            put_u16be(&mut t278, eo, if last { 0xFFFF } else { (CAT_ENTRY / 2 * (i + 1)) as u16 });
            put_u32be(&mut t278, eo + 2, addr(tries[i].0)?);
            put_u32be(&mut t278, eo + 6, tries[i].1 as u32);
            put_u16be(&mut t278, eo + 0x0E, tries[i].2);
            put_u16be(&mut t278, eo + 0x10, 0x4C02);
            put_u32be(&mut t278, eo + 0x12, addr(rec_at)?);
            put_u32be(&mut t278, eo + 0x16, (rs.len() * REC_W) as u32);
            put_u16be(&mut t278, eo + 0x1A, REC_W as u16);
            put_u16be(&mut t278, eo + 0x30, if last { 0xFFFF } else { (CAT_ENTRY / 2) as u16 });
            t278[eo + 0x32] = (CAT_CR / 2) as u8;
            t278[eo + 0x33] = CAT_KW as u8;
            put_u16be(&mut t278, eo + 0x34, i as u16);
            put_u16be(&mut t278, eo + 0x36, 0x0800);
            put_u16be(&mut t278, eo + 0x38, 3);
            t278[eo + 0x3A..eo + 0x42].copy_from_slice(b"CATEGORY");
            put_u16be(&mut t278, eo + 0x42, pt.area);
            put_u16be(&mut t278, eo + 0x44, 0xFFFF);
            put_u16be(&mut t278, eo + 0x46, *code);
        }
        out.extend_from_slice(&t15);
        out.extend_from_slice(&near);
        out.extend_from_slice(&t278);
        out.extend_from_slice(&body);
        put_u32be(&mut out, 0x800 + 6 * 15, addr(at_cat)?);
        put_u16be(&mut out, 0x800 + 6 * 15 + 4, (t15_len / ALIGN) as u16);
        put_u32be(&mut out, 0x800 + 6 * 278, addr(at278)?);
        put_u16be(&mut out, 0x800 + 6 * 278 + 4, (t278_len / ALIGN) as u16);
    }

    // 3. Subcategory frames (slot 279, 1-byte ASCII trie keys)
    if !sub_pairs.is_empty() {
        pad_align(&mut out, ALIGN);
        let at279 = out.len();
        let sub_groups: Vec<((u16, u16), Vec<(Vec<u8>, usize, usize)>, Vec<[u8; REC]>)> = sub_pairs
            .par_iter()
            .map(|&pair| {
                let (ks, rs) = select_subset(&all_keys, &all_recs, &cs_of, |cs| cs == pair);
                let narrow = ks
                    .into_iter()
                    .map(|(u, s, c)| (narrow_key(&u, pt.kw), s, c))
                    .collect();
                (pair, narrow, rs)
            })
            .collect();
        let n = sub_groups.len();
        let t279_len = ALIGN * ((SUB_ENTRY * n + ALIGN - 1) / ALIGN);
        let mut t279 = vec![0u8; t279_len];
        let mut body = Vec::new();
        let p_body = at279 + t279_len;
        let built_tries: Vec<(Vec<u8>, u16)> = sub_groups
            .par_iter()
            .map(|(_pair, ks, _rs)| build_trie(ks, SUB_CR, SUB_KW, REC_W))
            .collect();
        let mut tries = Vec::with_capacity(n);
        for (node_b, f) in built_tries {
            tries.push((p_body + body.len(), node_b.len() / 2, f));
            body.extend_from_slice(&node_b);
            pad_align(&mut body, ALIGN);
        }
        for (i, ((cat, sub), _ks, rs)) in sub_groups.iter().enumerate() {
            let rec_at = p_body + body.len();
            for r in rs {
                body.extend_from_slice(r);
            }
            pad_align(&mut body, ALIGN);
            let last = i + 1 == n;
            let eo = SUB_ENTRY * i;
            put_u16be(&mut t279, eo, if last { 0xFFFF } else { (SUB_ENTRY / 2 * (i + 1)) as u16 });
            put_u32be(&mut t279, eo + 2, addr(tries[i].0)?);
            put_u32be(&mut t279, eo + 6, tries[i].1 as u32);
            put_u16be(&mut t279, eo + 0x0E, tries[i].2);
            put_u16be(&mut t279, eo + 0x10, 0x4C02);
            put_u32be(&mut t279, eo + 0x12, addr(rec_at)?);
            put_u32be(&mut t279, eo + 0x16, (rs.len() * REC_W) as u32);
            put_u16be(&mut t279, eo + 0x1A, REC_W as u16);
            put_u16be(&mut t279, eo + 0x30, if last { 0xFFFF } else { (SUB_ENTRY / 2) as u16 });
            t279[eo + 0x32] = (SUB_CR / 2) as u8;
            t279[eo + 0x33] = SUB_KW as u8;
            put_u16be(&mut t279, eo + 0x34, i as u16);
            put_u16be(&mut t279, eo + 0x36, 0x0C00);
            put_u16be(&mut t279, eo + 0x38, 4);
            t279[eo + 0x3A..eo + 0x46].copy_from_slice(b"SUB-CATEGORY");
            put_u16be(&mut t279, eo + 0x46, pt.area);
            put_u16be(&mut t279, eo + 0x48, 0xFFFF);
            put_u16be(&mut t279, eo + 0x4A, *cat);
            put_u16be(&mut t279, eo + 0x4C, *sub);
        }
        out.extend_from_slice(&t279);
        out.extend_from_slice(&body);
        put_u32be(&mut out, 0x800 + 6 * 279, addr(at279)?);
        put_u16be(&mut out, 0x800 + 6 * 279 + 4, (t279_len / ALIGN) as u16);
    }

    let check = read_point_qy8(&out)?;
    if check.names.len() != new_names.len() {
        bail!("POI readback mismatch: {} != {}", check.names.len(), new_names.len());
    }
    let (cmp_b, ind_b) = wrap_cmp(&out);
    let out_r1 = out_dir.join("REFER001");
    fs::create_dir_all(&out_r1)?;
    fs::write(out_r1.join(format!("POINT{:03}.DAT.cmp", country_num)), &cmp_b)?;
    fs::write(out_r1.join(format!("POINT{:03}.DAT.ind", country_num)), &ind_b)?;

    Ok(PoiBuildStats {
        total_names: new_names.len(),
        kept_outside,
        settlements,
        settlements_resnapped,
        settlements_unsnapped,
        osm_own,
        osm_nbr,
        skipped_no_road,
        cats: cat_codes.len(),
        keys: all_keys.len(),
        plain_bytes: out.len(),
        cmp_bytes: cmp_b.len(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_poi_name_roundtrip_and_classify() {
        let (la, lo, x, y) = parcel_point(38.7223, -9.1393);
        let rec = NameRecord {
            name: "FARMÁCIA SÃO JOÃO".to_string(),
            levels: vec![26, 10, 6, 35],
            nlevel: 4,
            category: 72,
            subcategory: 0xFFFF,
            lat: la,
            lon: lo,
            x,
            y,
            glat: la,
            glon: lo,
            address: "AV DA LIBERDADE".to_string(),
            house: "10".to_string(),
            items: Vec::new(),
            refs: vec![(2, 0x40, 12), (3, 0x40, 18)],
            tel_idx: Some(3),
            flags: 0x0C,
        };
        let enc = encode_name_record(&rec).unwrap();
        let dec = parse_name_record(&enc).unwrap();
        assert_eq!(dec.name, "FARMÁCIA SÃO JOÃO");
        assert_eq!(dec.house, "10");
        assert_eq!(dec.tel_idx, Some(3));
        assert_eq!(encode_name_record(&dec).unwrap(), enc);

        assert_eq!(classify_pt_poi(&[("amenity", "fuel"), ("brand", "Galp")]), Some((2, 400)));
        assert_eq!(classify_pt_poi(&[("amenity", "fuel"), ("brand", "BP Portugal")]), Some((2, 403)));
        assert_eq!(classify_pt_poi(&[("amenity", "pharmacy")]), Some((72, 0xFFFF)));

        let ks = ascii_word_keys("FARMÁCIA SÃO JOÃO", 2);
        assert_eq!(ks.len(), 3);
        assert!(ks.iter().all(|(k, _)| k.chunks(2).all(|c| c[1] == 0)));
    }
}
