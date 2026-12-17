"""
geolocaliza_osm.py — geocodificador OFFLINE independente (OpenStreetMap)
──────────────────────────────────────────────────────────────────────────
Fonte: extrato .osm.pbf do Geofabrik (Brasil inteiro ou por macro-região).
       https://download.geofabrik.de/south-america/brazil.html

Feito para rodar EM PARALELO com geolocaliza_offline.py (CNEFE/geocodebr):
  • fonte de dados totalmente independente do IBGE (mapeamento colaborativo);
  • serve para VALIDAÇÃO CRUZADA — geocodifica de novo e mede a distância
    entre o ponto do OSM e o ponto da CNEFE;
  • e para preencher lacunas (endereços/loteamentos novos que a CNEFE 2022
    não tem).

Rede: usada SÓ em `--baixar` (download do .pbf + INSTALL spatial do DuckDB).
Depois disso, 100% offline.

Reaproveita a MESMA normalização de texto do geolocaliza_offline.py, então as
chaves de junção são comparáveis entre as duas bases.

FLUXO
─────
  máquina com internet:   python geolocaliza_osm.py --baixar --regiao brazil
  qualquer máquina:       python geolocaliza_osm.py --construir
  validar CNEFE:          python geolocaliza_osm.py --validar dengue_geo.csv \
                              --col-logradouro NM_LOGRADO --col-numero NU_NUMERO \
                              --col-lat lat --col-lon lon --saida dengue_val.csv
  geocodificar direto:    python geolocaliza_osm.py --entrada x.csv --modo generico \
                              --col-municipio MUN --col-logradouro RUA --col-numero NUM
"""

import os
import sys
import time
import logging
from pathlib import Path
from typing import Optional

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

try:
    import duckdb
except ImportError:
    sys.exit("❌  pip install duckdb")
import pandas as pd

# Reaproveita normalização e tipos do módulo CNEFE (mesma pasta)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from geolocaliza_offline import (          # noqa: E402
    _pad_texto, _pad_numero, _pad_cep, _pad_uf,
    CamposEndereco, definir_campos,
)

logging.basicConfig(format="%(asctime)s  %(levelname)-7s  %(message)s",
                    datefmt="%H:%M:%S", level=logging.INFO)
log = logging.getLogger("geocode-osm")

# ─────────────────────────────────────────────────────────────────
#  CONFIG
# ─────────────────────────────────────────────────────────────────
_AQUI = Path(__file__).resolve().parent
OFFLINE = os.environ.get("GEOCODEBR_OFFLINE", "1") not in ("0", "false", "False", "")

OSM_DIR = Path(os.environ.get("OSM_DIR", _AQUI / "dados" / "osm"))
OSM_ENDERECOS  = OSM_DIR / "osm_enderecos.parquet"      # gerado por --construir
OSM_LOGRADOUROS = OSM_DIR / "osm_logradouros.parquet"   # gerado por --construir

_GEOFABRIK = "https://download.geofabrik.de/south-america/"
REGIOES = {
    "brazil":       _GEOFABRIK + "brazil-latest.osm.pbf",
    "norte":        _GEOFABRIK + "brazil/norte-latest.osm.pbf",
    "nordeste":     _GEOFABRIK + "brazil/nordeste-latest.osm.pbf",
    "sudeste":      _GEOFABRIK + "brazil/sudeste-latest.osm.pbf",
    "sul":          _GEOFABRIK + "brazil/sul-latest.osm.pbf",
    "centro-oeste": _GEOFABRIK + "brazil/centro-oeste-latest.osm.pbf",
}

RAIO_VALIDACAO_M = 800     # match por número acima disso → alerta_divergencia
RAIO_LOG_MAX_M   = 15000   # match por eixo de logradouro só vale dentro deste raio


def _con(mem_limit: str = "6GB", threads: Optional[int] = None) -> duckdb.DuckDBPyConnection:
    import tempfile
    c = duckdb.connect()
    c.execute("LOAD spatial;")
    c.execute(f"SET threads={threads or min(8, os.cpu_count() or 4)}")
    c.execute(f"SET memory_limit='{mem_limit}'")
    c.execute(f"SET temp_directory='{tempfile.gettempdir()}/duckdb_osm'")
    return c


def _pbf_local() -> Optional[Path]:
    if os.environ.get("OSM_PBF"):
        p = Path(os.environ["OSM_PBF"])
        return p if p.exists() else None
    cands = sorted(OSM_DIR.glob("*.osm.pbf"), key=lambda p: p.stat().st_size, reverse=True)
    return cands[0] if cands else None


# ─────────────────────────────────────────────────────────────────
#  --baixar  (único ponto de rede)
# ─────────────────────────────────────────────────────────────────
def baixar_osm(regiao: str = "brazil", verbose: bool = True) -> Path:
    import requests
    if regiao not in REGIOES:
        sys.exit(f"região inválida: {regiao}. opções: {', '.join(REGIOES)}")
    OSM_DIR.mkdir(parents=True, exist_ok=True)
    url = REGIOES[regiao]
    dest = OSM_DIR / Path(url).name
    tmp = dest.with_suffix(dest.suffix + ".part")

    if verbose:
        log.info(f"Baixando {url}")
    with requests.get(url, stream=True, timeout=1200) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length", 0))
        baixado = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                baixado += len(chunk)
                if verbose and total:
                    print(f"\r  {baixado/1e6:8.0f} / {total/1e6:.0f} MB", end="")
    print()
    tmp.replace(dest)
    if verbose:
        log.info(f"✓ {dest}  ({dest.stat().st_size/1e6:.0f} MB)")

    # extensão spatial do DuckDB (baixada uma vez, fica em ~/.duckdb/extensions)
    try:
        c = duckdb.connect(); c.execute("INSTALL spatial;"); c.close()
        log.info("✓ extensão spatial do DuckDB instalada")
    except Exception as e:
        log.warning(f"não consegui instalar 'spatial' agora: {e}")
    return dest


# ─────────────────────────────────────────────────────────────────
#  --construir  (pbf  →  parquets normalizados)
# ─────────────────────────────────────────────────────────────────
def construir_base_osm(pbf: Optional[Path] = None, verbose: bool = True) -> None:
    pbf = pbf or _pbf_local()
    if not pbf or not pbf.exists():
        sys.exit(
            f"\n  .osm.pbf não encontrado em {OSM_DIR}\n"
            f"  rode:  python geolocaliza_osm.py --baixar --regiao brazil\n"
        )
    OSM_DIR.mkdir(parents=True, exist_ok=True)
    c = _con()

    # UDFs de normalização (mesmas do lado CNEFE)
    from duckdb.typing import VARCHAR
    c.create_function("nlog", lambda s: _pad_texto(s, abbreviate=True),
                      [VARCHAR], VARCHAR, null_handling="special")
    c.create_function("nloc", lambda s: _pad_texto(s, abbreviate=True),
                      [VARCHAR], VARCHAR, null_handling="special")
    c.create_function("nmun", lambda s: _pad_texto(s, abbreviate=False),
                      [VARCHAR], VARCHAR, null_handling="special")
    c.create_function("nnum", lambda s: (str(_pad_numero(s)) if _pad_numero(s) else None),
                      [VARCHAR], VARCHAR, null_handling="special")
    c.create_function("ncep", _pad_cep, [VARCHAR], VARCHAR, null_handling="special")

    t0 = time.time()
    p = pbf.as_posix()

    # Estratégia em 2 passadas para NÃO materializar os ~334 milhões de nós do
    # Brasil (isso enche disco). Lê o .pbf algumas vezes (barato) e só guarda os
    # nós realmente referenciados por vias com endereço / com nome.
    if verbose:
        log.info(f"[1/4] Vias com endereço e vias nomeadas de {pbf.name} ...")
    c.execute(f"""
        CREATE TABLE w_addr AS
        SELECT id, refs,
               tags['addr:street']      AS logradouro,
               tags['addr:housenumber'] AS numero,
               tags['addr:city']        AS municipio,
               tags['addr:suburb']      AS localidade,
               tags['addr:postcode']    AS cep
        FROM ST_ReadOSM('{p}')
        WHERE kind='way'
          AND tags['addr:street'] IS NOT NULL AND tags['addr:housenumber'] IS NOT NULL;
    """)
    c.execute(f"""
        CREATE TABLE w_hw AS
        SELECT id, refs,
               tags['name']      AS logradouro,
               tags['addr:city'] AS municipio
        FROM ST_ReadOSM('{p}')
        WHERE kind='way' AND tags['highway'] IS NOT NULL AND tags['name'] IS NOT NULL;
    """)

    if verbose:
        log.info(f"[2/4] IDs de nós necessários + coordenadas ({time.time()-t0:.0f}s) ...")
    c.execute("""
        CREATE TABLE need AS
        SELECT DISTINCT UNNEST(refs) AS id FROM w_addr
        UNION
        SELECT DISTINCT UNNEST(refs) AS id FROM w_hw;
    """)
    c.execute(f"""
        CREATE TABLE nodes AS
        SELECT o.id, o.lat, o.lon
        FROM ST_ReadOSM('{p}') o SEMI JOIN need USING (id)
        WHERE o.kind='node';
    """)
    if verbose:
        log.info(f"      {c.execute('SELECT count(*) FROM nodes').fetchone()[0]:,} nós "
                 f"guardados (de ~334 mi) ({time.time()-t0:.0f}s)")

    if verbose:
        log.info(f"[3/4] osm_enderecos.parquet ({time.time()-t0:.0f}s) ...")
    c.execute(f"""
        CREATE TABLE n_addr AS
        SELECT tags['addr:street']      AS logradouro,
               tags['addr:housenumber'] AS numero,
               tags['addr:city']        AS municipio,
               tags['addr:suburb']      AS localidade,
               tags['addr:postcode']    AS cep,
               lat, lon
        FROM ST_ReadOSM('{p}')
        WHERE kind='node'
          AND tags['addr:street'] IS NOT NULL AND tags['addr:housenumber'] IS NOT NULL;
    """)
    c.execute(f"""
        COPY (
            WITH _end AS (
                SELECT logradouro, numero, municipio, localidade, cep, lat, lon FROM n_addr
                UNION ALL
                SELECT a.logradouro, a.numero, a.municipio, a.localidade, a.cep,
                       AVG(n.lat) AS lat, AVG(n.lon) AS lon
                FROM (SELECT *, UNNEST(refs) AS ref FROM w_addr) a
                JOIN nodes n ON n.id = a.ref
                GROUP BY a.id, a.logradouro, a.numero, a.municipio, a.localidade, a.cep
            )
            SELECT nlog(logradouro) AS logradouro,
                   nnum(numero)     AS numero,
                   nmun(municipio)  AS municipio,
                   nloc(localidade) AS localidade,
                   ncep(cep)        AS cep,
                   lat, lon
            FROM _end
            WHERE lat IS NOT NULL AND lon IS NOT NULL AND nlog(logradouro) IS NOT NULL
        ) TO '{OSM_ENDERECOS.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
    """)
    n_end = c.execute(f"SELECT count(*) FROM read_parquet('{OSM_ENDERECOS.as_posix()}')").fetchone()[0]
    if verbose:
        log.info(f"      ✓ {n_end:,} endereços ({time.time()-t0:.0f}s)")

    if verbose:
        log.info(f"[4/4] osm_logradouros.parquet ({time.time()-t0:.0f}s) ...")
    #  Um centroide POR VIA (h.id) — nunca colapsar "Av. Brasil" do país todo
    #  num ponto só. O "mais próximo do ponto CNEFE" escolhe o segmento certo.
    c.execute(f"""
        COPY (
            SELECT logradouro, municipio, lat, lon, n_nos FROM (
                SELECT h.id,
                       nlog(h.logradouro) AS logradouro,
                       nmun(h.municipio)  AS municipio,
                       AVG(n.lat) AS lat, AVG(n.lon) AS lon, count(*) AS n_nos
                FROM (SELECT id, logradouro, municipio, UNNEST(refs) AS ref FROM w_hw) h
                JOIN nodes n ON n.id = h.ref
                GROUP BY h.id, nlog(h.logradouro), nmun(h.municipio)
            ) WHERE logradouro IS NOT NULL
        ) TO '{OSM_LOGRADOUROS.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD);
    """)
    n_log = c.execute(f"SELECT count(*) FROM read_parquet('{OSM_LOGRADOUROS.as_posix()}')").fetchone()[0]
    if verbose:
        log.info(f"      ✓ {n_log:,} eixos ({time.time()-t0:.0f}s)")
    c.close()
    if verbose:
        log.info("Pronto. Agora dá para rodar --validar / --entrada sem internet.")


# ─────────────────────────────────────────────────────────────────
#  helpers de normalização do input
# ─────────────────────────────────────────────────────────────────
def _norm_input(df: pd.DataFrame, campos: CamposEndereco) -> pd.DataFrame:
    p = campos.presentes()
    out = pd.DataFrame(index=df.index)
    out["municipio"]  = df[p["municipio"]].map(lambda x: _pad_texto(x, abbreviate=False)) if "municipio" in p else None
    out["logradouro"] = df[p["logradouro"]].map(lambda x: _pad_texto(x, abbreviate=True)) if "logradouro" in p else None
    out["numero"]     = df[p["numero"]].map(_pad_numero) if "numero" in p else None
    out["localidade"] = df[p["localidade"]].map(lambda x: _pad_texto(x, abbreviate=True)) if "localidade" in p else None
    out["_rid"] = range(len(df))
    return out


def _checar_base():
    if not OSM_ENDERECOS.exists():
        sys.exit(f"\n  base OSM não construída. rode:\n"
                 f"    python geolocaliza_osm.py --construir\n")


# ─────────────────────────────────────────────────────────────────
#  --validar : compara um CSV já geocodificado pela CNEFE com o OSM
# ─────────────────────────────────────────────────────────────────
def validar_com_osm(
    entrada: str, saida: str,
    col_logradouro: str, col_numero: Optional[str],
    col_lat: str, col_lon: str,
    col_municipio: Optional[str] = None,
    sep: str = ";", encoding: str = "utf-8-sig",
) -> pd.DataFrame:
    """Para cada linha já geocodificada (col_lat/col_lon = ponto CNEFE), procura
    o mesmo logradouro+número no OSM e escolhe o candidato MAIS PRÓXIMO do ponto
    CNEFE (isso desambigua ruas homônimas sem precisar de limites municipais).
    Acrescenta: lat_osm, lon_osm, match_osm, dist_osm_cnefe_m, alerta_divergencia.
    """
    _checar_base()
    df = pd.read_csv(entrada, sep=sep, encoding=encoding, dtype=str, low_memory=False)
    log.info(f"{len(df):,} linhas de {entrada}")

    n = pd.DataFrame(index=df.index)
    n["_rid"] = range(len(df))
    n["logradouro"] = df[col_logradouro].map(lambda x: _pad_texto(x, abbreviate=True))
    n["numero"] = df[col_numero].map(_pad_numero) if col_numero else None
    n["lat_cnefe"] = pd.to_numeric(df[col_lat], errors="coerce")
    n["lon_cnefe"] = pd.to_numeric(df[col_lon], errors="coerce")

    c = _con()
    c.register("inp", n)
    c.execute(f"CREATE TEMP TABLE end_osm AS SELECT * FROM read_parquet('{OSM_ENDERECOS.as_posix()}')")
    c.execute(f"CREATE TEMP TABLE log_osm AS SELECT * FROM read_parquet('{OSM_LOGRADOUROS.as_posix()}')")

    # 1) match por logradouro + número, mais próximo do ponto CNEFE
    c.execute("""
        CREATE TEMP TABLE m_num AS
        SELECT _rid, lat_osm, lon_osm, dist_m, 'numero' AS match_osm FROM (
            SELECT i._rid, e.lat AS lat_osm, e.lon AS lon_osm,
                   ST_Distance_Sphere(ST_Point(i.lon_cnefe,i.lat_cnefe),
                                      ST_Point(e.lon,e.lat)) AS dist_m,
                   row_number() OVER (PARTITION BY i._rid ORDER BY
                       ST_Distance_Sphere(ST_Point(i.lon_cnefe,i.lat_cnefe),
                                          ST_Point(e.lon,e.lat))) AS rk
            FROM inp i
            JOIN end_osm e
              ON e.logradouro = i.logradouro
             AND TRY_CAST(e.numero AS BIGINT) = TRY_CAST(i.numero AS BIGINT)
            WHERE i.numero IS NOT NULL AND i.lat_cnefe IS NOT NULL
        ) WHERE rk = 1;
    """)
    # 2) sobra → match por eixo de logradouro (nome), mais próximo do ponto CNEFE.
    #    Só vale se o eixo mais próximo estiver a menos de RAIO_LOG_MAX_M do
    #    ponto CNEFE (senão é homônimo em outra cidade → não conclui nada).
    c.execute(f"""
        CREATE TEMP TABLE m_log AS
        SELECT _rid, lat_osm, lon_osm, dist_m, 'logradouro' AS match_osm FROM (
            SELECT i._rid, l.lat AS lat_osm, l.lon AS lon_osm,
                   ST_Distance_Sphere(ST_Point(i.lon_cnefe,i.lat_cnefe),
                                      ST_Point(l.lon,l.lat)) AS dist_m,
                   row_number() OVER (PARTITION BY i._rid ORDER BY
                       ST_Distance_Sphere(ST_Point(i.lon_cnefe,i.lat_cnefe),
                                          ST_Point(l.lon,l.lat))) AS rk
            FROM inp i
            JOIN log_osm l ON l.logradouro = i.logradouro
            WHERE i.lat_cnefe IS NOT NULL
              AND i._rid NOT IN (SELECT _rid FROM m_num)
        ) WHERE rk = 1 AND dist_m <= {RAIO_LOG_MAX_M};
    """)
    res = c.execute(f"""
        SELECT i._rid,
               COALESCE(a.lat_osm, b.lat_osm) AS lat_osm,
               COALESCE(a.lon_osm, b.lon_osm) AS lon_osm,
               COALESCE(a.match_osm, b.match_osm, 'nenhum') AS match_osm,
               COALESCE(a.dist_m, b.dist_m) AS dist_osm_cnefe_m
        FROM inp i
        LEFT JOIN m_num a USING (_rid)
        LEFT JOIN m_log b USING (_rid)
        ORDER BY i._rid
    """).df()
    c.close()

    res["alerta_divergencia"] = (
        (res["match_osm"] == "numero") & (res["dist_osm_cnefe_m"] > RAIO_VALIDACAO_M)
    )
    out = pd.concat([df.reset_index(drop=True),
                     res.drop(columns=["_rid"]).reset_index(drop=True)], axis=1)
    out.to_csv(saida, sep=";", index=False, encoding="utf-8-sig")

    ok = res["match_osm"].ne("nenhum").sum()
    al = res["alerta_divergencia"].sum()
    med = res.loc[res["match_osm"] == "numero", "dist_osm_cnefe_m"].median()
    log.info(f"✅ {saida}")
    log.info(f"   cruzados com OSM: {ok:,}/{len(df):,} ({100*ok/len(df):.1f}%)")
    log.info(f"   match por número: mediana da distância CNEFE↔OSM = "
             f"{med:.0f} m" if pd.notna(med) else "   (sem match por número)")
    log.info(f"   ⚠️  divergências > {RAIO_VALIDACAO_M} m (match por número): {al:,}")
    return out


# ─────────────────────────────────────────────────────────────────
#  --entrada : geocodificação direta pelo OSM (independente da CNEFE)
# ─────────────────────────────────────────────────────────────────
def geocode_osm(
    df: pd.DataFrame, campos: CamposEndereco,
    sep: str = ";",
) -> pd.DataFrame:
    """Geocodifica pelo OSM. Chaves usam addr:city (normalizado) como município.
    Cascata:  o1 município+logradouro+número  →  o2 município+logradouro (eixo)
              →  o3 município (centroide dos endereços OSM da cidade)."""
    _checar_base()
    n = _norm_input(df, campos)
    c = _con()
    c.register("inp", n)
    c.execute(f"CREATE TEMP TABLE end_osm AS SELECT * FROM read_parquet('{OSM_ENDERECOS.as_posix()}')")
    c.execute(f"CREATE TEMP TABLE log_osm AS SELECT * FROM read_parquet('{OSM_LOGRADOUROS.as_posix()}')")

    c.execute("""
        CREATE TEMP TABLE out_osm (_rid INT, lat DOUBLE, lon DOUBLE, tipo_osm VARCHAR, n_osm INT);

        INSERT INTO out_osm
        SELECT i._rid, AVG(e.lat), AVG(e.lon), 'o1_num', count(*)
        FROM inp i JOIN end_osm e
          ON e.municipio = i.municipio AND e.logradouro = i.logradouro
         AND TRY_CAST(e.numero AS BIGINT) = TRY_CAST(i.numero AS BIGINT)
        WHERE i.municipio IS NOT NULL AND i.logradouro IS NOT NULL AND i.numero IS NOT NULL
        GROUP BY i._rid;

        INSERT INTO out_osm
        SELECT i._rid, AVG(l.lat), AVG(l.lon), 'o2_log', SUM(l.n_nos)
        FROM inp i JOIN log_osm l
          ON l.municipio = i.municipio AND l.logradouro = i.logradouro
        WHERE i.municipio IS NOT NULL AND i.logradouro IS NOT NULL
          AND i._rid NOT IN (SELECT _rid FROM out_osm)
        GROUP BY i._rid;

        INSERT INTO out_osm
        SELECT i._rid, AVG(e.lat), AVG(e.lon), 'o3_mun', count(*)
        FROM inp i JOIN end_osm e ON e.municipio = i.municipio
        WHERE i.municipio IS NOT NULL
          AND i._rid NOT IN (SELECT _rid FROM out_osm)
        GROUP BY i._rid;
    """)
    res = c.execute("""
        SELECT i._rid, o.lat AS lat_osm, o.lon AS lon_osm, o.tipo_osm, o.n_osm
        FROM inp i LEFT JOIN out_osm o USING (_rid) ORDER BY i._rid
    """).df()
    c.close()
    out = pd.concat([df.reset_index(drop=True),
                     res.drop(columns=["_rid"]).reset_index(drop=True)], axis=1)
    n_ok = res["lat_osm"].notna().sum()
    log.info(f"OSM geocodificou {n_ok:,}/{len(df):,} ({100*n_ok/len(df):.1f}%)")
    return out


# ─────────────────────────────────────────────────────────────────
#  CLI
# ─────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Geocodificador offline independente (OpenStreetMap).")
    ap.add_argument("--baixar", action="store_true", help="baixa o .pbf (precisa de internet)")
    ap.add_argument("--regiao", default="brazil", choices=list(REGIOES),
                    help="qual extrato baixar (default: brazil)")
    ap.add_argument("--construir", action="store_true", help="pbf → parquets normalizados")
    ap.add_argument("--validar", metavar="CSV",
                    help="CSV já geocodificado pela CNEFE (compara e mede distância)")
    ap.add_argument("--entrada", metavar="CSV", help="geocodificar direto pelo OSM")
    ap.add_argument("--saida", default="osm_saida.csv")
    ap.add_argument("--modo", choices=["generico"], default="generico")
    ap.add_argument("--sep", default=";")
    ap.add_argument("--encoding", default="utf-8-sig")
    for c in ("municipio", "logradouro", "numero", "localidade", "lat", "lon"):
        ap.add_argument(f"--col-{c}")
    args = ap.parse_args()

    if args.baixar:
        os.environ["GEOCODEBR_OFFLINE"] = "0"
        baixar_osm(args.regiao)
        sys.exit(0)
    if args.construir:
        construir_base_osm()
        sys.exit(0)
    if args.validar:
        if not (args.col_logradouro and args.col_lat and args.col_lon):
            ap.error("--validar exige --col-logradouro, --col-lat, --col-lon (e idealmente --col-numero)")
        validar_com_osm(args.validar, args.saida,
                        col_logradouro=args.col_logradouro, col_numero=args.col_numero,
                        col_lat=args.col_lat, col_lon=args.col_lon,
                        col_municipio=args.col_municipio, sep=args.sep, encoding=args.encoding)
        sys.exit(0)
    if args.entrada:
        if not (args.col_municipio and args.col_logradouro):
            ap.error("--entrada exige ao menos --col-municipio e --col-logradouro")
        df = pd.read_csv(args.entrada, sep=args.sep, encoding=args.encoding, dtype=str, low_memory=False)
        campos = definir_campos(estado="__uf__", municipio=args.col_municipio,
                                logradouro=args.col_logradouro, numero=args.col_numero,
                                localidade=args.col_localidade)
        out = geocode_osm(df, campos)
        out.to_csv(args.saida, sep=";", index=False, encoding="utf-8-sig")
        log.info(f"✅ {args.saida}")
        sys.exit(0)
    ap.print_help()
