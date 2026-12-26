// SPDX-License-Identifier: GPL-3.0-or-later
//! Parallel `.osm.pbf` extractors using `osmpbf` + `rayon`.

use crate::clarion::{dist_m, Boundary};
use crate::ev::EvStationInput;
use crate::frway::RampInput;
use crate::poi::{classify_pt_poi, is_poi_tag_key, PoiInput};
use crate::zcode::norm_postcode;
use anyhow::{Context, Result};
use osmpbf::{Element, ElementReader};
use regex::Regex;
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::Path;

const ALONG_M: f64 = 40.0;
const NEAR_M: f64 = 2500.0;
const EV_DUP_M: f64 = 25.0;
const EV_CELLS: f64 = 2000.0;

fn parse_ev_count(raw: Option<&str>) -> i64 {
    let v = raw.unwrap_or("").trim().to_ascii_lowercase();
    if matches!(v.as_str(), "" | "no" | "0") {
        return 0;
    }
    v.split(';')
        .next()
        .unwrap_or("")
        .trim()
        .parse::<i64>()
        .map(|n| n.clamp(1, 99))
        .unwrap_or(1)
}

fn eval_ev_station(tags: &[(&str, &str)]) -> Option<(i64, i64)> {
    let get = |k: &str| tags.iter().find(|&&(tk, _)| tk == k).map(|&(_, v)| v);
    if get("amenity") != Some("charging_station") {
        return None;
    }
    if get("motorcar") == Some("no") {
        return None;
    }
    if matches!(get("access"), Some("private") | Some("no")) {
        return None;
    }
    let has_any_socket = tags
        .iter()
        .any(|&(k, _)| k.starts_with("socket:") && k.matches(':').count() == 1);
    if matches!(get("bicycle"), Some("yes") | Some("designated"))
        && get("motorcar").is_none()
        && !has_any_socket
    {
        return None;
    }
    if !has_any_socket {
        let cap = parse_ev_count(get("capacity")).max(1);
        return Some((0, cap));
    }
    let mut quick = 0i64;
    let mut normal = 0i64;
    for &(k, v) in tags {
        if let Some(kind) = k.strip_prefix("socket:") {
            if kind.contains(':') {
                continue;
            }
            let cnt = parse_ev_count(Some(v));
            if kind == "chademo" {
                quick += cnt;
            } else if matches!(kind, "type2" | "type2_cable" | "schuko" | "typee") {
                normal += cnt;
            }
        }
    }
    if quick > 0 || normal > 0 {
        Some((quick, normal))
    } else {
        None
    }
}

#[derive(Clone)]
struct RawEvItem {
    is_way: bool,
    id: i64,
    st: EvStationInput,
}

fn build_ev_input(lat: f64, lon: f64, quick: i64, normal: i64, tags: &[(&str, &str)]) -> EvStationInput {
    let get = |k: &str| tags.iter().find(|&&(tk, _)| tk == k).map(|&(_, v)| v);
    let name = get("name")
        .or_else(|| get("operator"))
        .or_else(|| get("brand"))
        .or_else(|| get("network"))
        .map(|s| s.trim().to_string());
    EvStationInput {
        lat,
        lon,
        quick,
        normal,
        name,
        street: get("addr:street").map(|s| s.to_string()),
        housenumber: get("addr:housenumber").map(|s| s.to_string()),
        phone: get("phone")
            .or_else(|| get("contact:phone"))
            .map(|s| s.to_string()),
    }
}

/// Extract EV charging stations (nodes + ways/areas) matching `extract_ev.py` parity.
pub fn extract_ev_from_pbf(
    pbf_path: &Path,
    bbox: (f64, f64, f64, f64),
    boundary: Option<&Boundary>,
) -> Result<Vec<EvStationInput>> {
    let (lon0, lat0, lon1, lat1) = bbox;
    let inside = |la: f64, lo: f64| -> bool {
        if !(lat0 <= la && la <= lat1 && lon0 <= lo && lo <= lon1) {
            return false;
        }
        boundary.map_or(true, |b| b.contains(lo, la))
    };

    // Pass 1: collect node stations + way station metadata & node refs
    let r1 = ElementReader::from_path(pbf_path).with_context(|| format!("opening {:?}", pbf_path))?;
    let (node_items, way_items) = r1.par_map_reduce(
        |elem| {
            let mut ni: Vec<RawEvItem> = Vec::new();
            let mut wi: Vec<(i64, i64, i64, Vec<i64>, EvStationInput)> = Vec::new();
            match elem {
                Element::Node(n) => {
                    if !n.tags().any(|(k, v)| k == "amenity" && v == "charging_station") {
                        return (ni, wi);
                    }
                    let (la, lo) = (n.lat(), n.lon());
                    if !inside(la, lo) {
                        return (ni, wi);
                    }
                    let tags: Vec<_> = n.tags().collect();
                    if let Some((q, nm)) = eval_ev_station(&tags) {
                        ni.push(RawEvItem {
                            is_way: false,
                            id: n.id(),
                            st: build_ev_input(la, lo, q, nm, &tags),
                        });
                    }
                }
                Element::DenseNode(n) => {
                    if !n.tags().any(|(k, v)| k == "amenity" && v == "charging_station") {
                        return (ni, wi);
                    }
                    let (la, lo) = (n.lat(), n.lon());
                    if !inside(la, lo) {
                        return (ni, wi);
                    }
                    let tags: Vec<_> = n.tags().collect();
                    if let Some((q, nm)) = eval_ev_station(&tags) {
                        ni.push(RawEvItem {
                            is_way: false,
                            id: n.id(),
                            st: build_ev_input(la, lo, q, nm, &tags),
                        });
                    }
                }
                Element::Way(w) => {
                    let tags: Vec<_> = w.tags().collect();
                    if let Some((q, nm)) = eval_ev_station(&tags) {
                        let refs: Vec<i64> = w.refs().collect();
                        if !refs.is_empty() {
                            wi.push((w.id(), q, nm, refs, build_ev_input(0.0, 0.0, q, nm, &tags)));
                        }
                    }
                }
                _ => {}
            }
            (ni, wi)
        },
        || (Vec::new(), Vec::new()),
        |(mut n1, mut w1), (mut n2, mut w2)| {
            n1.append(&mut n2);
            w1.append(&mut w2);
            (n1, w1)
        },
    )?;

    let mut all = node_items;
    if !way_items.is_empty() {
        let mut need: HashSet<i64> = HashSet::new();
        for (_, _, _, refs, _) in &way_items {
            need.extend(refs.iter().copied());
        }
        let r2 = ElementReader::from_path(pbf_path)?;
        let coords: HashMap<i64, (f64, f64)> = r2.par_map_reduce(
            |elem| {
                let mut m = HashMap::new();
                match elem {
                    Element::Node(n) if need.contains(&n.id()) => {
                        m.insert(n.id(), (n.lat(), n.lon()));
                    }
                    Element::DenseNode(n) if need.contains(&n.id()) => {
                        m.insert(n.id(), (n.lat(), n.lon()));
                    }
                    _ => {}
                }
                m
            },
            HashMap::new,
            |mut a, b| {
                a.extend(b);
                a
            },
        )?;
        for (wid, _q, _nm, refs, mut st) in way_items {
            let mut sum_la = 0.0;
            let mut sum_lo = 0.0;
            let mut cnt = 0usize;
            for nid in refs {
                if let Some(&(la, lo)) = coords.get(&nid) {
                    sum_la += la;
                    sum_lo += lo;
                    cnt += 1;
                }
            }
            if cnt == 0 {
                continue;
            }
            let la = sum_la / cnt as f64;
            let lo = sum_lo / cnt as f64;
            if inside(la, lo) {
                st.lat = la;
                st.lon = lo;
                all.push(RawEvItem {
                    is_way: true,
                    id: wid,
                    st,
                });
            }
        }
    }

    // Exact extract_ev.py merge_twins: node before way; merge way into node within 25 m.
    all.sort_by_key(|it| (it.is_way as u8, it.id));
    let mut kept: Vec<RawEvItem> = Vec::with_capacity(all.len());
    let mut grid: HashMap<(i64, i64), Vec<usize>> = HashMap::new();
    for item in all {
        let cy = (item.st.lat * EV_CELLS).floor() as i64;
        let cx = (item.st.lon * EV_CELLS).floor() as i64;
        let span = (EV_DUP_M / (111_195.0 / EV_CELLS * item.st.lat.to_radians().cos().max(0.01))).ceil() as i64;
        let mut best: Option<(f64, usize)> = None;
        for dy in -1..=1 {
            for dx in -span..=span {
                if let Some(bucket) = grid.get(&(cy + dy, cx + dx)) {
                    for &qi in bucket {
                        if kept[qi].is_way != item.is_way {
                            let d = dist_m(item.st.lat, item.st.lon, kept[qi].st.lat, kept[qi].st.lon);
                            if d <= EV_DUP_M && best.map_or(true, |(bd, _)| d < bd) {
                                best = Some((d, qi));
                            }
                        }
                    }
                }
            }
        }
        if let Some((_, qi)) = best {
            let dst = &mut kept[qi].st;
            dst.quick = dst.quick.max(item.st.quick);
            dst.normal = dst.normal.max(item.st.normal);
            if dst.name.is_none() {
                dst.name = item.st.name;
            }
            if dst.street.is_none() {
                dst.street = item.st.street;
            }
            if dst.housenumber.is_none() {
                dst.housenumber = item.st.housenumber;
            }
            if dst.phone.is_none() {
                dst.phone = item.st.phone;
            }
            continue;
        }
        let idx = kept.len();
        kept.push(item);
        grid.entry((cy, cx)).or_default().push(idx);
    }
    kept.sort_by(|a, b| {
        a.st.lat
            .partial_cmp(&b.st.lat)
            .unwrap()
            .then(a.st.lon.partial_cmp(&b.st.lon).unwrap())
            .then(a.id.cmp(&b.id))
    });
    Ok(kept.into_iter().map(|x| x.st).collect())
}

/// Extract postcodes on nodes inside `bbox` in parallel using `osmpbf`.
pub fn extract_postcodes_from_pbf(
    pbf_path: &Path,
    bbox: (f64, f64, f64, f64),
) -> Result<BTreeMap<String, (f64, f64)>> {
    let (lon0, lat0, lon1, lat1) = bbox;
    let reader = ElementReader::from_path(pbf_path)
        .with_context(|| format!("opening {:?}", pbf_path))?;
    let found = reader.par_map_reduce(
        |elem| {
            let mut m = BTreeMap::new();
            let (lat, lon, pc) = match elem {
                Element::Node(n) => {
                    let (la, lo) = (n.lat(), n.lon());
                    if !(lat0 <= la && la <= lat1 && lon0 <= lo && lo <= lon1) {
                        return m;
                    }
                    match n.tags().find(|&(k, _)| k == "addr:postcode") {
                        Some((_, v)) => (la, lo, v),
                        None => return m,
                    }
                }
                Element::DenseNode(n) => {
                    let (la, lo) = (n.lat(), n.lon());
                    if !(lat0 <= la && la <= lat1 && lon0 <= lo && lo <= lon1) {
                        return m;
                    }
                    match n.tags().find(|&(k, _)| k == "addr:postcode") {
                        Some((_, v)) => (la, lo, v),
                        None => return m,
                    }
                }
                _ => return m,
            };
            for code in norm_postcode(pc) {
                m.entry(code).or_insert((lat, lon));
            }
            m
        },
        BTreeMap::new,
        |mut a, b| {
            for (k, v) in b {
                a.entry(k).or_insert(v);
            }
            a
        },
    )?;
    Ok(found)
}

fn clean_poi_name(tags: &[(&str, &str)], cat: u16) -> Option<String> {
    let get = |k: &str| tags.iter().find(|&&(tk, _)| tk == k).map(|&(_, v)| v);
    let raw = get("name").or_else(|| {
        if matches!(cat, 2 | 14 | 34 | 35 | 71 | 72) {
            get("brand")
        } else {
            None
        }
    })?;
    let latin: String = raw.chars().filter(|&ch| (ch as u32) <= 0x024F).collect();
    let up = latin.to_uppercase().split_whitespace().collect::<Vec<_>>().join(" ");
    let cap: String = up.chars().take(46).collect();
    if cap.is_empty() { None } else { Some(cap) }
}

/// Extract Portuguese POIs (nodes + ways) in parallel from `.osm.pbf`.
pub fn extract_pois_from_pbf(
    pbf_path: &Path,
    bbox: (f64, f64, f64, f64),
    boundary: Option<&Boundary>,
) -> Result<Vec<PoiInput>> {
    let (lon0, lat0, lon1, lat1) = bbox;
    let inside = |la: f64, lo: f64| -> bool {
        if !(lat0 <= la && la <= lat1 && lon0 <= lo && lo <= lon1) {
            return false;
        }
        boundary.map_or(true, |b| b.contains(lo, la))
    };

    // Pass 1: POI nodes + POI ways (storing first node ref as centroid proxy)
    let r1 = ElementReader::from_path(pbf_path)?;
    let (node_pois, way_pois) = r1.par_map_reduce(
        |elem| {
            let mut np: Vec<PoiInput> = Vec::new();
            let mut wp: Vec<(i64, u16, u16, String)> = Vec::new();
            match elem {
                Element::Node(n) => {
                    if !n.tags().any(|(k, _)| is_poi_tag_key(k)) {
                        return (np, wp);
                    }
                    let (la, lo) = (n.lat(), n.lon());
                    if !(lat0 <= la && la <= lat1 && lon0 <= lo && lo <= lon1) {
                        return (np, wp);
                    }
                    let tags: Vec<_> = n.tags().collect();
                    if let Some((cat, sub)) = classify_pt_poi(&tags) {
                        if let Some(name) = clean_poi_name(&tags, cat) {
                            if inside(la, lo) {
                                np.push(PoiInput { cat, sub, name, lat: la, lon: lo });
                            }
                        }
                    }
                }
                Element::DenseNode(n) => {
                    if !n.tags().any(|(k, _)| is_poi_tag_key(k)) {
                        return (np, wp);
                    }
                    let (la, lo) = (n.lat(), n.lon());
                    if !(lat0 <= la && la <= lat1 && lon0 <= lo && lo <= lon1) {
                        return (np, wp);
                    }
                    let tags: Vec<_> = n.tags().collect();
                    if let Some((cat, sub)) = classify_pt_poi(&tags) {
                        if let Some(name) = clean_poi_name(&tags, cat) {
                            if inside(la, lo) {
                                np.push(PoiInput { cat, sub, name, lat: la, lon: lo });
                            }
                        }
                    }
                }
                Element::Way(w) => {
                    if !w.tags().any(|(k, _)| is_poi_tag_key(k)) {
                        return (np, wp);
                    }
                    let tags: Vec<_> = w.tags().collect();
                    if let Some((cat, sub)) = classify_pt_poi(&tags) {
                        if let Some(name) = clean_poi_name(&tags, cat) {
                            if let Some(nid) = w.refs().next() {
                                wp.push((nid, cat, sub, name));
                            }
                        }
                    }
                }
                _ => {}
            }
            (np, wp)
        },
        || (Vec::new(), Vec::new()),
        |(mut n1, mut w1), (mut n2, mut w2)| {
            n1.append(&mut n2);
            w1.append(&mut w2);
            (n1, w1)
        },
    )?;

    let mut all = node_pois;
    if !way_pois.is_empty() {
        let need: HashSet<i64> = way_pois.iter().map(|&(nid, _, _, _)| nid).collect();
        let r2 = ElementReader::from_path(pbf_path)?;
        let coords: HashMap<i64, (f64, f64)> = r2.par_map_reduce(
            |elem| {
                let mut m = HashMap::new();
                match elem {
                    Element::Node(n) if need.contains(&n.id()) => {
                        m.insert(n.id(), (n.lat(), n.lon()));
                    }
                    Element::DenseNode(n) if need.contains(&n.id()) => {
                        m.insert(n.id(), (n.lat(), n.lon()));
                    }
                    _ => {}
                }
                m
            },
            HashMap::new,
            |mut a, b| {
                a.extend(b);
                a
            },
        )?;
        for (nid, cat, sub, name) in way_pois {
            if let Some(&(la, lo)) = coords.get(&nid) {
                if inside(la, lo) {
                    all.push(PoiInput { cat, sub, name, lat: la, lon: lo });
                }
            }
        }
    }

    // Deduplicate on (cat, name, (lat*2000), (lon*2000)) matching tools/qy8_extras.py
    let mut seen: HashSet<(u16, String, i32, i32)> = HashSet::with_capacity(all.len());
    let mut out = Vec::with_capacity(all.len());
    for item in all {
        let key = (
            item.cat,
            item.name.clone(),
            (item.lat * 2000.0) as i32,
            (item.lon * 2000.0) as i32,
        );
        if seen.insert(key) {
            out.push(item);
        }
    }
    Ok(out)
}

fn oneway_dir(hw: &str, tags: &[(&str, &str)]) -> i8 {
    let ow = tags
        .iter()
        .find(|&&(k, _)| k == "oneway")
        .map(|&(_, v)| v.trim().to_ascii_lowercase());
    match ow.as_deref() {
        Some("yes") | Some("true") | Some("1") => 1,
        Some("-1") | Some("reverse") => -1,
        Some("no") | Some("false") | Some("0") => 0,
        _ => {
            if hw == "motorway" || hw == "motorway_link" {
                1
            } else {
                0
            }
        }
    }
}

fn along(pts: &[(f64, f64)], dist: f64) -> (f64, f64) {
    let seg: Vec<f64> = pts
        .windows(2)
        .map(|w| dist_m(w[0].0, w[0].1, w[1].0, w[1].1))
        .collect();
    let total: f64 = seg.iter().sum();
    let mut want = if total >= 2.0 * dist { dist } else { total / 2.0 };
    for (w, s) in pts.windows(2).zip(seg) {
        if want <= s && s > 0.0 {
            let t = want / s;
            return (w[0].0 + (w[1].0 - w[0].0) * t, w[0].1 + (w[1].1 - w[0].1) * t);
        }
        want -= s;
    }
    *pts.last().unwrap()
}

/// Extract motorway/trunk entrance and exit ramps from `.osm.pbf`.
pub fn extract_frway_from_pbf(pbf_path: &Path, refs_pattern: &str) -> Result<Vec<RampInput>> {
    let re = Regex::new(refs_pattern)?;
    let reader1 = ElementReader::from_path(pbf_path)?;
    let (mains, links) = reader1.par_map_reduce(
        |elem| {
            let mut m: Vec<(Vec<String>, Vec<i64>)> = Vec::new();
            let mut l: Vec<(Vec<i64>, String, i64, bool)> = Vec::new();
            if let Element::Way(w) = elem {
                let tags: Vec<_> = w.tags().collect();
                let hw = match tags.iter().find(|&&(k, _)| k == "highway") {
                    Some((_, v)) => *v,
                    None => return (m, l),
                };
                if hw == "motorway" || hw == "trunk" {
                    let ref_val = tags
                        .iter()
                        .find(|&&(k, _)| k == "ref")
                        .map(|&(_, v)| v)
                        .unwrap_or("");
                    let refs: Vec<String> = ref_val
                        .split(';')
                        .map(|x| x.trim().replace(' ', ""))
                        .filter(|r| !r.is_empty() && re.is_match(r))
                        .collect();
                    if !refs.is_empty() {
                        m.push((refs, w.refs().collect()));
                    }
                } else if hw == "motorway_link" || hw == "trunk_link" {
                    let mut nodes: Vec<i64> = w.refs().collect();
                    let ow = oneway_dir(hw, &tags);
                    if ow < 0 {
                        nodes.reverse();
                    }
                    let dest = tags
                        .iter()
                        .find(|&&(k, _)| k == "destination")
                        .map(|&(_, v)| v.to_string())
                        .unwrap_or_default();
                    l.push((nodes, dest, w.id(), ow == 0));
                }
            }
            (m, l)
        },
        || (Vec::new(), Vec::new()),
        |(mut m1, mut l1), (mut m2, mut l2)| {
            m1.append(&mut m2);
            l1.append(&mut l2);
            (m1, l1)
        },
    )?;

    let mut want: HashSet<i64> = HashSet::new();
    for (_, ns) in &mains {
        want.extend(ns.iter().copied());
    }
    for (ns, _, _, _) in &links {
        want.extend(ns.iter().copied());
    }

    let reader2 = ElementReader::from_path(pbf_path)?;
    let (loc, junctions) = reader2.par_map_reduce(
        |elem| {
            let mut lc: HashMap<i64, (f64, f64)> = HashMap::new();
            let mut jn: HashMap<i64, String> = HashMap::new();
            match elem {
                Element::Node(n) if want.contains(&n.id()) => {
                    lc.insert(n.id(), (n.lat(), n.lon()));
                    if n.tags().any(|(k, v)| k == "highway" && v == "motorway_junction") {
                        if let Some((_, nm)) = n.tags().find(|&(k, _)| k == "name") {
                            if !nm.trim().is_empty() {
                                jn.insert(n.id(), nm.to_string());
                            }
                        }
                    }
                }
                Element::DenseNode(n) if want.contains(&n.id()) => {
                    lc.insert(n.id(), (n.lat(), n.lon()));
                    if n.tags().any(|(k, v)| k == "highway" && v == "motorway_junction") {
                        if let Some((_, nm)) = n.tags().find(|&(k, _)| k == "name") {
                            if !nm.trim().is_empty() {
                                jn.insert(n.id(), nm.to_string());
                            }
                        }
                    }
                }
                _ => {}
            }
            (lc, jn)
        },
        || (HashMap::new(), HashMap::new()),
        |(mut l1, mut j1), (l2, j2)| {
            l1.extend(l2);
            j1.extend(j2);
            (l1, j1)
        },
    )?;

    let mut on: HashMap<i64, HashSet<&str>> = HashMap::new();
    for (refs, nodes) in &mains {
        for &n in nodes {
            let s = on.entry(n).or_default();
            for r in refs {
                s.insert(r.as_str());
            }
        }
    }
    let mut named: HashMap<&str, Vec<((f64, f64), &str)>> = HashMap::new();
    for (&nid, nm) in &junctions {
        if let Some(&pos) = loc.get(&nid) {
            if let Some(rs) = on.get(&nid) {
                for &r in rs {
                    named.entry(r).or_default().push((pos, nm.as_str()));
                }
            }
        }
    }

    let mut out = Vec::new();
    for (nodes, dest, way_id, both) in &links {
        if nodes.len() < 2 || nodes.iter().any(|n| !loc.contains_key(n)) {
            continue;
        }
        let pts: Vec<(f64, f64)> = nodes.iter().map(|n| loc[n]).collect();
        let mut pts_rev = pts.clone();
        pts_rev.reverse();
        let mut ends: Vec<(&str, i64, &[(f64, f64)])> = vec![
            ("exit", nodes[0], &pts),
            ("entrance", *nodes.last().unwrap(), &pts_rev),
        ];
        if *both {
            ends.push(("entrance", nodes[0], &pts));
            ends.push(("exit", *nodes.last().unwrap(), &pts_rev));
        }
        for (kind, node, line) in ends {
            let Some(rs) = on.get(&node) else { continue };
            let mut routes: Vec<&str> = rs.iter().copied().collect();
            routes.sort_unstable();
            let at = along(line, ALONG_M);
            let npos = loc[&node];
            for route in routes {
                let mut name: Option<String> = if kind == "exit" {
                    junctions.get(&node).cloned()
                } else {
                    None
                };
                if name.is_none() {
                    if let Some(list) = named.get(route) {
                        if let Some((jpos, nm)) = list
                            .iter()
                            .min_by(|a, b| {
                                dist_m(a.0 .0, a.0 .1, npos.0, npos.1)
                                    .partial_cmp(&dist_m(b.0 .0, b.0 .1, npos.0, npos.1))
                                    .unwrap()
                            })
                        {
                            if dist_m(jpos.0, jpos.1, npos.0, npos.1) <= NEAR_M {
                                name = Some((*nm).to_string());
                            }
                        }
                    }
                }
                if name.is_none() && !dest.is_empty() {
                    let first = dest.split(';').next().unwrap_or("").trim();
                    if !first.is_empty() {
                        name = Some(first.to_string());
                    }
                }
                let Some(nm) = name else { continue };
                let clean = nm.split_whitespace().collect::<Vec<_>>().join(" ");
                if clean.is_empty() {
                    continue;
                }
                out.push(RampInput {
                    route: route.to_string(),
                    kind: kind.to_string(),
                    name: clean,
                    way: Some(*way_id),
                    lat: at.0,
                    lon: at.1,
                });
            }
        }
    }
    out.sort_by(|a, b| {
        a.route
            .cmp(&b.route)
            .then(a.lat.partial_cmp(&b.lat).unwrap())
            .then(a.lon.partial_cmp(&b.lon).unwrap())
            .then(a.kind.cmp(&b.kind))
    });
    Ok(out)
}
