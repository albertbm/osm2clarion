// SPDX-License-Identifier: GPL-3.0-or-later
//! Native multi-core Clarion QY8 (X08-03-00) map extras CLI.

mod clarion;
mod ev;
mod frway;
mod house;
mod pbf;
mod poi;
mod tiles;
mod zcode;

use anyhow::{bail, Result};
use clap::{Parser, Subcommand};
use clarion::{parse_bbox, unwrap_cmp, Boundary, SpatialLadder, PT_BBOX_DEFAULT};
use std::fs;
use std::path::PathBuf;
use std::time::Instant;

#[derive(Parser)]
#[command(name = "qy8-extras", about = "Native Rust Clarion QY8 (X08-03-00) extras builder")]
struct Cli {
    /// Run built-in synthetic self-tests
    #[arg(long)]
    selftest: bool,

    #[command(subcommand)]
    cmd: Option<Cmd>,
}

#[derive(Subcommand)]
enum Cmd {
    /// Round-trip verify a stock QY8 REFER002/POINT*.DAT file
    EvCheck { stock_ev: PathBuf },
    /// Build QY8 REFER002/POINT027.DAT and COORD001.DAT from PBF or JSON
    Ev {
        stock_ev: PathBuf,
        stock_coord: PathBuf,
        stock_point: PathBuf,
        out_dir: PathBuf,
        #[arg(long)]
        pbf: Option<PathBuf>,
        #[arg(long)]
        ev_json: Option<PathBuf>,
        #[arg(long)]
        boundary: Option<PathBuf>,
        #[arg(long, default_value_t = 27)]
        country_num: u16,
        #[arg(long, allow_hyphen_values = true, default_value_t = format!("{},{},{},{}", PT_BBOX_DEFAULT.0, PT_BBOX_DEFAULT.1, PT_BBOX_DEFAULT.2, PT_BBOX_DEFAULT.3))]
        bbox: String,
    },
    /// Round-trip verify a stock QY8 REFER001/ZCODE*.DAT.{cmp,ind} pair
    ZcodeCheck {
        stock_cmp: PathBuf,
        stock_ind: PathBuf,
    },
    /// Merge OSM postcodes onto stock QY8 REFER001/ZCODE*.DAT.{cmp,ind}
    Zcode {
        stock_cmp: PathBuf,
        stock_ind: PathBuf,
        pbf: PathBuf,
        stock_point: PathBuf,
        out_dir: PathBuf,
        #[arg(long, default_value_t = 27)]
        country_num: u16,
        #[arg(long, allow_hyphen_values = true, default_value_t = format!("{},{},{},{}", PT_BBOX_DEFAULT.0, PT_BBOX_DEFAULT.1, PT_BBOX_DEFAULT.2, PT_BBOX_DEFAULT.3))]
        bbox: String,
    },
    /// Round-trip verify a stock QY8 REFER001/FRWAY*.DAT.{cmp,ind} pair
    FrwayCheck {
        stock_cmp: PathBuf,
        stock_ind: PathBuf,
    },
    /// Build QY8 REFER001/FRWAY*.DAT.{cmp,ind} from PBF or JSON
    Frway {
        stock_cmp: PathBuf,
        stock_ind: PathBuf,
        stock_point: PathBuf,
        out_dir: PathBuf,
        #[arg(long)]
        pbf: Option<PathBuf>,
        #[arg(long)]
        frway_json: Option<PathBuf>,
        #[arg(long)]
        boundary: Option<PathBuf>,
        #[arg(long, default_value = "^(A|IC|IP|E)[0-9]+(-[0-9]+)?$")]
        refs: String,
        #[arg(long, num_args = 0..)]
        tiles: Vec<PathBuf>,
        #[arg(long, num_args = 0..)]
        shapes: Vec<PathBuf>,
        #[arg(long, default_value_t = 27)]
        country_num: u16,
        #[arg(long, allow_hyphen_values = true, default_value_t = format!("{},{},{},{}", PT_BBOX_DEFAULT.0, PT_BBOX_DEFAULT.1, PT_BBOX_DEFAULT.2, PT_BBOX_DEFAULT.3))]
        bbox: String,
    },
    /// Round-trip verify all name records in a stock QY8 REFER001/POINT*.DAT.{cmp,ind}
    PoiCheck {
        stock_cmp: PathBuf,
        stock_ind: PathBuf,
    },
    /// Build QY8 REFER001/POINT*.DAT.{cmp,ind} from PBF
    Poi {
        stock_cmp: PathBuf,
        stock_ind: PathBuf,
        pbf: PathBuf,
        out_dir: PathBuf,
        #[arg(long)]
        boundary: Option<PathBuf>,
        #[arg(long, num_args = 0..)]
        tiles: Vec<PathBuf>,
        #[arg(long, default_value_t = 0)]
        adm_lang: u16,
        #[arg(long, default_value_t = 27)]
        country_num: u16,
        #[arg(long, allow_hyphen_values = true, default_value_t = format!("{},{},{},{}", PT_BBOX_DEFAULT.0, PT_BBOX_DEFAULT.1, PT_BBOX_DEFAULT.2, PT_BBOX_DEFAULT.3))]
        bbox: String,
    },
    /// Build QY8 level-0 building map files (`HOUSE001/B*.DAT`) from PBF
    House {
        #[arg(long)]
        pbf: PathBuf,
        #[arg(long)]
        out_dir: PathBuf,
        #[arg(long)]
        template: Option<PathBuf>,
        #[arg(long)]
        boundary: Option<PathBuf>,
        #[arg(long)]
        cells: Option<PathBuf>,
        #[arg(long, value_enum, default_value_t = house::HouseMode::Cities)]
        house_mode: house::HouseMode,
        #[arg(long, value_enum)]
        format: Option<house::ClarionFormat>,
        #[arg(long, default_value_t = 1)]
        floors: u16,
        #[arg(long, allow_hyphen_values = true, default_value_t = format!("{},{},{},{}", PT_BBOX_DEFAULT.0, PT_BBOX_DEFAULT.1, PT_BBOX_DEFAULT.2, PT_BBOX_DEFAULT.3))]
        bbox: String,
    },
    /// Build selected extras together, loading stock POINT and road tiles once
    All {
        #[arg(long)]
        stock_dir: PathBuf,
        #[arg(long)]
        pbf: PathBuf,
        #[arg(long)]
        out_dir: PathBuf,
        #[arg(long)]
        boundary: Option<PathBuf>,
        #[arg(long)]
        template: Option<PathBuf>,
        #[arg(long)]
        cells: Option<PathBuf>,
        #[arg(long, num_args = 0..)]
        tiles: Vec<PathBuf>,
        #[arg(long, num_args = 0..)]
        shapes: Vec<PathBuf>,
        #[arg(long, default_value = "^(A|IC|IP|E)[0-9]+(-[0-9]+)?$")]
        refs: String,
        #[arg(long, default_value_t = 0)]
        adm_lang: u16,
        #[arg(long, default_value_t = 27)]
        country_num: u16,
        #[arg(long, value_enum, default_value_t = house::HouseMode::Off)]
        house_mode: house::HouseMode,
        #[arg(long, default_value_t = 1)]
        floors: u16,
        #[arg(long, allow_hyphen_values = true, default_value_t = format!("{},{},{},{}", PT_BBOX_DEFAULT.0, PT_BBOX_DEFAULT.1, PT_BBOX_DEFAULT.2, PT_BBOX_DEFAULT.3))]
        bbox: String,
        #[arg(long)]
        ev: bool,
        #[arg(long)]
        zcode: bool,
        #[arg(long)]
        frway: bool,
        #[arg(long)]
        poi: bool,
    },
}

fn run_selftest() -> Result<()> {
    let (lw, lo_w, x, y) = clarion::parcel_point(38.7223, -9.1393);
    assert_eq!((lw, lo_w), (0x9D0E, 0xC96F));
    let (la2, lo2) = clarion::parcel_latlon(lw, lo_w, x, y);
    assert!((la2 - 38.7223).abs() < 1e-4 && (lo2 - (-9.1393)).abs() < 1e-4);
    let (rlw, rlo, _, _) = clarion::parcel_point(64.1466, -21.9426);
    assert_eq!((rlw, rlo), (0xB01F, 0xC30D));

    let pfx = vec![0u8; 0x1000];
    let df = vec![0u8; 0x300];
    let mut nb_hdr = vec![0u8; 0x100];
    nb_hdr[0..2].copy_from_slice(&[0xFF, 0xFF]);
    let fac = ev::encode_ev_facility(&ev::EvFacility {
        flags: 0x0C,
        lat_w: lw,
        lon_w: lo_w,
        xw: 0x0800 | x,
        y,
        info_idx: 0,
        levels: vec![26, 10, 6, 35],
        detail: 0x0215,
        name: b"POSTO LISBOA".to_vec(),
        address: b"10@AV DA LIBERDADE".to_vec(),
        arrival: 0,
        parking: 0,
    })?;
    let inf = ev::encode_ev_info(&ev::EvInfo {
        phone: b"+351210000000".to_vec(),
        extended: b"1 3;3 3;".to_vec(),
        installed: b"POSTO LISBOA".to_vec(),
        limitation: Vec::new(),
        capacity: vec![0, 0],
        plug: ev::encode_ev_plug(1, 2),
        image: vec![0, 0],
    });
    let leaf = ev::EvLeaf {
        fac_idx: 0,
        lat_w: lw,
        lon_w: lo_w,
        xw: 0x0800 | x,
        y,
        detail: 0x0215,
        w9: 0x017F,
        w10: 0x24,
        w11: 0xC000,
        w12: 0x20,
        name: b"POSTO LISBOA".to_vec(),
    };
    let ev_bin = ev::assemble_ev_qy8(&pfx, &df, &nb_hdr, &[fac], &[inf], &[leaf])?;
    assert_eq!(ev::read_ev_qy8(&ev_bin)?.leaves.len(), 1);

    let mut zm = zcode::ZcodeMap::new();
    zm.insert(b"1000".to_vec(), vec![vec![26, 10, 6, 35]]);
    let zb = zcode::assemble_zcode_map(&vec![0u8; zcode::ZCODE_TRIE_AT], &zm)?;
    assert_eq!(zcode::read_zcode_map(&zb)?.1, zm);

    let rm = frway::FrwayRamp {
        name: b"SAIDA 1".to_vec(),
        levels: vec![26, 10, 6, 35],
        attr: frway::FRWAY_EXIT,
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
    let fb = frway::assemble_frway_qy8(
        &vec![0u8; frway::FRWAY_TRIE_AT],
        &vec![0u8; 0x200],
        &[(b"A1".to_vec(), vec![rm])],
    )?;
    assert_eq!(frway::read_frway_qy8(&fb)?.routes.len(), 1);

    let nr = poi::NameRecord {
        name: "FARMÁCIA SÃO JOÃO".to_string(),
        levels: vec![26, 10, 6, 35],
        nlevel: 4,
        category: 72,
        subcategory: 0xFFFF,
        lat: lw,
        lon: lo_w,
        x,
        y,
        glat: lw,
        glon: lo_w,
        address: String::new(),
        house: String::new(),
        items: Vec::new(),
        refs: vec![(2, 0x40, 1), (3, 0x40, 2)],
        tel_idx: None,
        flags: 0x0C,
    };
    let enc_nr = poi::encode_name_record(&nr)?;
    assert_eq!(poi::parse_name_record(&enc_nr)?.name, "FARMÁCIA SÃO JOÃO");

    // 6. HOUSE001 level-0 header + wbits=13 (0x58 0x85) record synthesis
    let cell = house::cell_of(-9.1393, 38.7223);
    let (lon0, lat0, _cw, _ch) = house::cell_geo(cell.0, cell.1, cell.2, cell.3);
    let hdr = house::TemplateHeader::default();
    let poly = geo::Polygon::new(
        geo::LineString::new(vec![
            geo::Coord { x: lon0 + 0.002, y: lat0 + 0.002 },
            geo::Coord { x: lon0 + 0.004, y: lat0 + 0.002 },
            geo::Coord { x: lon0 + 0.004, y: lat0 + 0.004 },
            geo::Coord { x: lon0 + 0.002, y: lat0 + 0.004 },
            geo::Coord { x: lon0 + 0.002, y: lat0 + 0.002 },
        ]),
        vec![],
    );
    let feat = house::PolyFeat {
        layer: 6,
        cls: 0x4064,
        floors: 1,
        bbox: (lon0 + 0.002, lat0 + 0.002, lon0 + 0.004, lat0 + 0.004),
        poly,
    };
    let (hbytes, hnsh, _) = house::build_cell_file(cell, &[&feat], &hdr)?
        .expect("synthetic house cell non-empty");
    assert!(hnsh >= 1 && hbytes.len() > 0x2200);
    assert_eq!(house::parse_building_floors(&[("building", "yes")]), None);
    assert_eq!(house::parse_building_floors(&[("building", "yes"), ("building:levels", "5")]), Some(5));
    assert_eq!(house::parse_building_floors(&[("building", "yes"), ("height", "18 m")]), Some(6));
    let z = clarion::zlib_compress_w13(b"HOUSE001-TEST-PAYLOAD");
    assert_eq!(&z[0..2], &[0x58, 0x85]);
    assert_eq!(z.len() % 2, 0);

    println!("qy8-extras selftest: 6/6 PASS");
    Ok(())
}

fn load_boundary(path: Option<&PathBuf>) -> Result<Option<Boundary>> {
    match path {
        Some(p) => Ok(Some(Boundary::from_wkb_file(p)?)),
        None => Ok(None),
    }
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    if cli.selftest {
        return run_selftest();
    }
    let t0 = Instant::now();
    match cli.cmd {
        Some(Cmd::EvCheck { stock_ev }) => ev::cmd_ev_check(&stock_ev)?,
        Some(Cmd::Ev {
            stock_ev,
            stock_coord,
            stock_point,
            out_dir,
            pbf,
            ev_json,
            boundary,
            country_num,
            bbox,
        }) => {
            let bb = parse_bbox(&bbox)?;
            let bnd = load_boundary(boundary.as_ref())?;
            let stations = match (pbf, ev_json) {
                (Some(p), _) => pbf::extract_ev_from_pbf(&p, bb, bnd.as_ref())?,
                (None, Some(j)) => serde_json::from_slice(&fs::read(j)?)?,
                (None, None) => bail!("provide either --pbf or --ev-json"),
            };
            let ladders = SpatialLadder::from_stock_point(&fs::read(&stock_point)?)?;
            let (kept, added, total, size) = ev::build_ev_from_stations(
                &fs::read(&stock_ev)?,
                &fs::read(&stock_coord)?,
                &ladders,
                &stations,
                bnd.as_ref(),
                bb,
                country_num,
                &out_dir,
            )?;
            println!(
                "EV BUILD OK: kept_outside={} osm_added={} total={} size={} B elapsed={:.2}s",
                kept,
                added,
                total,
                size,
                t0.elapsed().as_secs_f64()
            );
        }
        Some(Cmd::ZcodeCheck { stock_cmp, stock_ind }) => zcode::cmd_zcode_check(&stock_cmp, &stock_ind)?,
        Some(Cmd::Zcode {
            stock_cmp,
            stock_ind,
            pbf,
            stock_point,
            out_dir,
            country_num,
            bbox,
        }) => {
            let bb = parse_bbox(&bbox)?;
            let found = pbf::extract_postcodes_from_pbf(&pbf, bb)?;
            let ladders = SpatialLadder::from_stock_point(&fs::read(&stock_point)?)?;
            let (ok, or, added, tk, tr, cmp_sz) = zcode::build_zcode_merge(
                &fs::read(&stock_cmp)?,
                &fs::read(&stock_ind)?,
                &ladders,
                &found,
                country_num,
                &out_dir,
            )?;
            println!(
                "ZCODE BUILD OK: stock_keys={} ({} recs) osm_new_keys={} total_keys={} ({} recs) cmp={} B elapsed={:.2}s",
                ok,
                or,
                added,
                tk,
                tr,
                cmp_sz,
                t0.elapsed().as_secs_f64()
            );
        }
        Some(Cmd::FrwayCheck { stock_cmp, stock_ind }) => frway::cmd_frway_check(&stock_cmp, &stock_ind)?,
        Some(Cmd::Frway {
            stock_cmp,
            stock_ind,
            stock_point,
            out_dir,
            pbf,
            frway_json,
            boundary,
            refs,
            tiles: tile_paths,
            shapes,
            country_num,
            bbox,
        }) => {
            let bb = parse_bbox(&bbox)?;
            let bnd = load_boundary(boundary.as_ref())?;
            let ramps = match (pbf, frway_json) {
                (Some(p), _) => pbf::extract_frway_from_pbf(&p, &refs)?,
                (None, Some(j)) => serde_json::from_slice(&fs::read(j)?)?,
                (None, None) => bail!("provide either --pbf or --frway-json"),
            };
            let ladders = SpatialLadder::from_stock_point(&fs::read(&stock_point)?)?;
            let (routes, n_ramps, kept, sway, snear, stwin, snoroad, cmp_sz) = frway::build_frway(
                &fs::read(&stock_cmp)?,
                &fs::read(&stock_ind)?,
                &ladders,
                &ramps,
                &tile_paths,
                &shapes,
                bnd.as_ref(),
                bb,
                country_num,
                &out_dir,
            )?;
            println!(
                "FRWAY BUILD OK: routes={} ramps={} (kept_outside={}, snapped_way={}, snapped_near={}, skipped_twin={}, skipped_no_road={}) cmp={} B elapsed={:.2}s",
                routes,
                n_ramps,
                kept,
                sway,
                snear,
                stwin,
                snoroad,
                cmp_sz,
                t0.elapsed().as_secs_f64()
            );
        }
        Some(Cmd::PoiCheck { stock_cmp, stock_ind }) => poi::cmd_poi_check(&stock_cmp, &stock_ind)?,
        Some(Cmd::Poi {
            stock_cmp,
            stock_ind,
            pbf,
            out_dir,
            boundary,
            tiles: tile_paths,
            adm_lang,
            country_num,
            bbox,
        }) => {
            let bb = parse_bbox(&bbox)?;
            let bnd = load_boundary(boundary.as_ref())?;
            let stock_raw = unwrap_cmp(&fs::read(&stock_cmp)?, &fs::read(&stock_ind)?)?;
            let ladders = SpatialLadder::from_stock_point(&stock_raw)?;
            let extracted = pbf::extract_pois_from_pbf(&pbf, bb, bnd.as_ref())?;
            let tile_recs = tiles::load_tile_records(&tile_paths)?;
            let st = poi::build_poi_with_data(
                &stock_raw,
                &ladders,
                &extracted,
                &tile_recs,
                bnd.as_ref(),
                bb,
                adm_lang,
                country_num,
                &out_dir,
            )?;
            println!(
                "POI BUILD OK: names={} (settlements={} resnapped={} unsnapped={} outside={} osm_own={} osm_nbr={} skipped={}) cats={} keys={} plain={} B cmp={} B elapsed={:.2}s",
                st.total_names,
                st.settlements,
                st.settlements_resnapped,
                st.settlements_unsnapped,
                st.kept_outside,
                st.osm_own,
                st.osm_nbr,
                st.skipped_no_road,
                st.cats,
                st.keys,
                st.plain_bytes,
                st.cmp_bytes,
                t0.elapsed().as_secs_f64()
            );
        }
        Some(Cmd::House {
            pbf,
            out_dir,
            template,
            boundary,
            cells,
            house_mode,
            format,
            floors,
            bbox,
        }) => {
            let bb = parse_bbox(&bbox)?;
            let bnd = load_boundary(boundary.as_ref())?;
            let mut hdr = match template.as_ref() {
                Some(t) => house::read_template_header(t)?,
                None => house::TemplateHeader::default(),
            };
            if let Some(f) = format {
                hdr.fmt = f;
            }
            let st = house::build_house_from_pbf(
                &pbf,
                &out_dir,
                &hdr,
                bb,
                bnd.as_ref(),
                cells.as_deref(),
                house_mode,
                floors,
            )?;
            println!(
                "HOUSE BUILD OK: mode={:?} cells={} files={} bytes={} shapes={} verts={} elapsed={:.2}s",
                house_mode,
                st.cells_selected,
                st.files_written,
                st.total_bytes,
                st.total_shapes,
                st.total_verts,
                t0.elapsed().as_secs_f64()
            );
        }
        Some(Cmd::All {
            stock_dir,
            pbf,
            out_dir,
            boundary,
            template,
            cells,
            tiles: tile_paths,
            shapes,
            refs,
            adm_lang,
            country_num,
            house_mode,
            floors,
            bbox,
            ev: do_ev,
            zcode: do_zcode,
            frway: do_frway,
            poi: do_poi,
        }) => {
            let bb = parse_bbox(&bbox)?;
            let bnd = load_boundary(boundary.as_ref())?;
            let stock_point_raw = fs::read(stock_dir.join("point_stock.DAT"))?;
            let ladders = SpatialLadder::from_stock_point(&stock_point_raw)?;
            let tile_recs = if do_frway || do_poi {
                Some(tiles::load_tile_records(&tile_paths)?)
            } else {
                None
            };
            println!("LOADED stock_point + tiles in {:.2}s", t0.elapsed().as_secs_f64());

            if do_ev {
                let ts = Instant::now();
                let stations = pbf::extract_ev_from_pbf(&pbf, bb, bnd.as_ref())?;
                let (kept, added, total, size) = ev::build_ev_from_stations(
                    &fs::read(stock_dir.join("ev_stock.DAT"))?,
                    &fs::read(stock_dir.join("coord_stock.DAT"))?,
                    &ladders,
                    &stations,
                    bnd.as_ref(),
                    bb,
                    country_num,
                    &out_dir,
                )?;
                println!(
                    "EV BUILD OK: kept_outside={} osm_added={} total={} size={} B elapsed={:.2}s",
                    kept, added, total, size, ts.elapsed().as_secs_f64()
                );
            }
            if do_zcode {
                let ts = Instant::now();
                let found = pbf::extract_postcodes_from_pbf(&pbf, bb)?;
                let (ok, or, added, tk, tr, cmp_sz) = zcode::build_zcode_merge(
                    &fs::read(stock_dir.join("zcode_stock.cmp"))?,
                    &fs::read(stock_dir.join("zcode_stock.ind"))?,
                    &ladders,
                    &found,
                    country_num,
                    &out_dir,
                )?;
                println!(
                    "ZCODE BUILD OK: stock_keys={} ({} recs) osm_new_keys={} total_keys={} ({} recs) cmp={} B elapsed={:.2}s",
                    ok, or, added, tk, tr, cmp_sz, ts.elapsed().as_secs_f64()
                );
            }
            if do_frway {
                let ts = Instant::now();
                let ramps = pbf::extract_frway_from_pbf(&pbf, &refs)?;
                let (routes, n_ramps, kept, sway, snear, stwin, snoroad, cmp_sz) =
                    frway::build_frway_with_tiles(
                        &fs::read(stock_dir.join("frway_stock.cmp"))?,
                        &fs::read(stock_dir.join("frway_stock.ind"))?,
                        &ladders,
                        &ramps,
                        tile_recs.as_ref().unwrap(),
                        &shapes,
                        bnd.as_ref(),
                        bb,
                        country_num,
                        &out_dir,
                    )?;
                println!(
                    "FRWAY BUILD OK: routes={} ramps={} (kept_outside={}, snapped_way={}, snapped_near={}, skipped_twin={}, skipped_no_road={}) cmp={} B elapsed={:.2}s",
                    routes, n_ramps, kept, sway, snear, stwin, snoroad, cmp_sz, ts.elapsed().as_secs_f64()
                );
            }
            if do_poi {
                let ts = Instant::now();
                let extracted = pbf::extract_pois_from_pbf(&pbf, bb, bnd.as_ref())?;
                let st = poi::build_poi_with_data(
                    &stock_point_raw,
                    &ladders,
                    &extracted,
                    tile_recs.as_ref().unwrap(),
                    bnd.as_ref(),
                    bb,
                    adm_lang,
                    country_num,
                    &out_dir,
                )?;
                println!(
                    "POI BUILD OK: names={} (settlements={} resnapped={} unsnapped={} outside={} osm_own={} osm_nbr={} skipped={}) cats={} keys={} plain={} B cmp={} B elapsed={:.2}s",
                    st.total_names,
                    st.settlements,
                    st.settlements_resnapped,
                    st.settlements_unsnapped,
                    st.kept_outside,
                    st.osm_own,
                    st.osm_nbr,
                    st.skipped_no_road,
                    st.cats,
                    st.keys,
                    st.plain_bytes,
                    st.cmp_bytes,
                    ts.elapsed().as_secs_f64()
                );
            }
            if house_mode != house::HouseMode::Off {
                let ts = Instant::now();
                let hdr = match template.as_ref() {
                    Some(t) => house::read_template_header(t)?,
                    None => house::TemplateHeader::default(),
                };
                let st = house::build_house_from_pbf(
                    &pbf,
                    &out_dir,
                    &hdr,
                    bb,
                    bnd.as_ref(),
                    cells.as_deref(),
                    house_mode,
                    floors,
                )?;
                println!(
                    "HOUSE BUILD OK: mode={:?} cells={} files={} bytes={} shapes={} verts={} elapsed={:.2}s",
                    house_mode,
                    st.cells_selected,
                    st.files_written,
                    st.total_bytes,
                    st.total_shapes,
                    st.total_verts,
                    ts.elapsed().as_secs_f64()
                );
            }
            println!("ALL DONE total_elapsed={:.2}s", t0.elapsed().as_secs_f64());
        }
        None => bail!("pass --selftest or a subcommand"),
    }
    Ok(())
}
