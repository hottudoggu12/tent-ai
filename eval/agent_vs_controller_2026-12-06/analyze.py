#!/usr/bin/env python3
"""Agent vs controller-only evaluation (READ-ONLY on inputs). Needs pandas+numpy.
Inputs (cwd or $EVAL_IN): slim_4x4.csv.gz, slim_2x2.csv.gz (slim copies of history/full/*.csv),
decisions.csv, decisions2x2.csv, live.log.  Outputs to $EVAL_OUT (default ./out)."""
import os, re, json, datetime as dt
import numpy as np, pandas as pd

IN = os.environ.get('EVAL_IN', '.'); OUT = os.environ.get('EVAL_OUT', './out'); os.makedirs(OUT, exist_ok=True)
ET = 'America/New_York'
T = lambda s: pd.Timestamp(s, tz=ET)
RNG = np.random.default_rng(0)

# ---------------------------------------------------------------- config
CFG = {
 '4x4': dict(on_h=17, off_h=5, vpd_center=1.2, temp_lit=(76, 80), temp_dark=(70, 72), rh_yard=(45, 65), rh_cap=65.0, offset_t=0.0,
             rho_min_lit=430, rho_min_dark=430),
 '2x2': dict(on_h=5, off_h=23, vpd_center=1.0, temp_lit=(75, 80), temp_dark=(70, 74), rh_yard=(60, 70), rh_cap=70.0, offset_t=-1.5,
             rho_min_lit=650, rho_min_dark=215),
}
WIDTHS = (0.10, 0.15, 0.20)
LIVE_MAX_AGE_MIN = 12

def svp(tc): return 0.6108 * np.exp(17.27 * tc / (tc + 237.3))

# ---------------------------------------------------------------- live.log dating
def parse_log(path):
    out = []; day = dt.date(2026, 11, 28); prev = None; started = False
    for ln in open(path, 'rb'):
        s = ln.decode('utf8', 'replace').rstrip('\n')
        if 'end backfill' in s: started = True; continue
        if not started: continue
        m = re.match(r'^(\d\d):(\d\d):(\d\d)\s+(.*)$', s)
        if not m: continue
        sec = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3])
        if prev is not None and sec < prev - 12 * 3600: day += dt.timedelta(days=1)
        prev = sec
        out.append((pd.Timestamp(dt.datetime.combine(day, dt.time(int(m[1]), int(m[2]), int(m[3]))), tz=ET), m[4]))
    return out

def targets_from_log(ev, tent):
    pre = r'^CYCLE' if tent == '4x4' else r'^T2x2\s+CYCLE'
    rows = []
    for ts, s in ev:
        m = re.match(pre + r'\s+(day|night)(?: (\w+))? \(target ([\d.]+)-([\d.]+)F, RH ([\d.]+)-([\d.]+), VPD ([\d.]+)-([\d.]+)\)', s)
        if m:
            g = m.groups(); rows.append(dict(ts=ts, per=g[0], t_lo=float(g[2]), t_hi=float(g[3]), rh_lo=float(g[4]), rh_hi=float(g[5]), v_lo=float(g[6]), v_hi=float(g[7])))
    return pd.DataFrame(rows).sort_values('ts')

# ---------------------------------------------------------------- load
def load(tent):
    c = CFG[tent]
    d = pd.read_csv(f'{IN}/slim_{tent}.csv.gz', low_memory=False)
    d['ts'] = pd.to_datetime(d.ts_utc, utc=True).dt.tz_convert(ET)
    d = d.drop_duplicates('ts').set_index('ts').sort_index()
    for col in d.columns:
        if col not in ('ts_utc', 'ts_local_et', 'flags', 'period', 'stage', 'ai_action', 'ai_hum_action', 'ai_reason', 'ai_applied', 'ai_decision_ts', 'active_host', 'writer',
                       'room_source', 'room2x2_source', 'wx_source', 'wx_ts', 'exhaust_mode', 'canopy_mode', 'dehum_mode', 'fan_mode', 'hum_state', 'hum_mode', 'watering_kind', 'last_watering_kind', 'last_watering_ts', 'source'):
            d[col] = pd.to_numeric(d[col], errors='coerce')
    d = d[d.index >= T('2026-10-30' if tent == '2x2' else '2026-10-01')]
    full = pd.date_range(d.index.min(), d.index.max(), freq='min', tz=ET)
    d = d.reindex(full); d.index.name = 'ts'
    d['temp'] = d.tent_temp_f + c['offset_t']
    if tent == '2x2':
        d['vpd'] = svp((d.temp - 32) / 1.8) * (1 - d.tent_rh_pct / 100)   # corrected (T-1.5F), same as the AI steers on
        d['vpd_raw'] = d.tent_vpd_kpa
    else:
        d['vpd'] = d.tent_vpd_kpa; d['vpd_raw'] = d.tent_vpd_kpa
    d['rh'] = d.tent_rh_pct
    d['valid'] = d[['temp', 'rh', 'vpd']].notna().all(axis=1)
    h = d.index.hour
    d['lit'] = ((h >= c['on_h']) | (h < c['off_h'])) if c['on_h'] > c['off_h'] else ((h >= c['on_h']) & (h < c['off_h']))
    return d

def live_mask(d, tent):
    f = 'decisions.csv' if tent == '4x4' else 'decisions2x2.csv'
    a = pd.read_csv(f'{IN}/{f}'); a['ts'] = pd.to_datetime(a.ts_local, utc=True, errors='coerce').dt.tz_convert(ET)
    a = a[(a['mode'] == 'apply') & a.ts.notna()]
    if tent == '2x2': a = a[~a.limit_notes.fillna('').str.contains('stale')]
    a = a.sort_values('ts')[['ts']].assign(last=lambda x: x.ts)
    m = pd.merge_asof(pd.DataFrame({'ts': d.index}), a, on='ts', direction='backward')
    age = (m.ts - m['last']).dt.total_seconds().values / 60
    return pd.Series(age <= LIVE_MAX_AGE_MIN, index=d.index)

# ---------------------------------------------------------------- regimes
def regimes(d, tent):
    live = live_mask(d, tent); r = pd.Series('', index=d.index); t = d.index
    if tent == '4x4':
        r[:] = 'AGENT'; r[~live] = 'STALE_HOLD'
        auto = d.exhaust_mode.ffill().eq('Auto') & (t >= T('2026-11-28 15:24'))
        r[auto] = 'CTRL_P2_AUTO'
        r[t < T('2026-11-28 15:24')] = 'TRANSITION'
        r[t < T('2026-11-28 12:13')] = 'CTRL_ONLY'
        r[t < T('2026-11-11')] = 'PRE_FLIP_EXCLUDED'
        era = pd.Series('E1', index=t); era[t >= T('2026-12-02 19:55')] = 'E2'; era[t >= T('2026-12-04 13:53')] = 'E3'; era[t >= T('2026-12-04 20:47')] = 'E4'
    else:
        r[:] = 'AGENT'; r[~live] = 'STALE_HOLD'
        r[t < T('2026-11-29 12:27')] = 'TRANSITION'
        r[t < T('2026-11-28 17:04')] = 'CTRL_ONLY'
        r[t < T('2026-11-08')] = 'CTRL_EARLY_HUMID'
        era = pd.Series('E1', index=t); era[t >= T('2026-12-02 12:40')] = 'E2'; era[t >= T('2026-12-04 11:09')] = 'E3'
    era[r.isin(['CTRL_ONLY', 'CTRL_EARLY_HUMID', 'PRE_FLIP_EXCLUDED', 'TRANSITION'])] = '-'
    return r, era

def add_targets(d, tent, ev):
    tg = targets_from_log(ev, tent)
    d = d.reset_index()
    for per, lit in (('day', True), ('night', False)):
        sub = tg[tg.per == per].drop(columns='per')
        m = pd.merge_asof(d[['ts']], sub, on='ts', direction='backward')
        for col in ('t_lo', 't_hi', 'rh_lo', 'rh_hi', 'v_lo', 'v_hi'):
            if col not in d: d[col] = np.nan
            d.loc[d.lit == lit, col] = m.loc[d.lit == lit, col].values
    return d.set_index('ts')

# ---------------------------------------------------------------- helpers
def runs(mask):
    """lengths (minutes) and start idx of consecutive True runs in a boolean numpy array"""
    m = np.r_[False, mask, False]; e = np.flatnonzero(m[1:] != m[:-1]); return e[::2], e[1::2] - e[::2]

def episodes(d, cond, min_len=3):
    """episodes of cond within contiguous same-regime stretches; attributed to regime/lit/era at the start minute"""
    arr = (cond & d.valid).values
    seg = ((d.regime != d.regime.shift()) | (~d.valid.rolling(2, min_periods=1).max().astype(bool))).cumsum().values
    out = []
    for s in np.unique(seg[arr]):
        idx = np.flatnonzero(seg == s); sub = arr[idx]
        st, ln = runs(sub)
        for a, l in zip(st, ln):
            if l >= min_len: out.append((d.index[idx[a]], l))
    e = pd.DataFrame(out, columns=['start', 'minutes'])
    if len(e):
        e['regime'] = d.regime.reindex(e.start).values; e['lit'] = d.lit.reindex(e.start).values; e['era'] = d.era.reindex(e.start).values
    return e

def pct(x): return float(np.round(100 * np.mean(x), 1)) if len(x) else np.nan

# ---------------------------------------------------------------- metrics per regime x light state
def metrics(d, tent, groupcols):
    c = CFG[tent]; rows = []
    cen = c['vpd_center']
    ep_hi = episodes(d, d.vpd > cen + 0.30); ep_lo = episodes(d, d.vpd < cen - 0.30); ep_cap = episodes(d, d.rh > c['rh_cap'])
    for key, g in d[d.valid].groupby(groupcols):
        key = key if isinstance(key, tuple) else (key,)
        reg, lit = key[0], key[1]; era = key[2] if len(key) > 2 else None
        if reg in ('PRE_FLIP_EXCLUDED',): continue
        n = len(g); days = n / (720 if (tent == '4x4') else (1080 if lit else 360)) if lit is not None else np.nan
        row = dict(tent=tent, regime=reg, era=era, state='lit' if lit else 'dark', minutes=n, block_days=round(n / (720 if tent == '4x4' else (1080 if lit else 360)), 1),
                   vpd_mean=round(g.vpd.mean(), 3), vpd_mad_center=round((g.vpd - cen).abs().mean(), 3), vpd_signed_bias=round((g.vpd - cen).mean(), 3), vpd_sd=round(g.vpd.std(), 3), vpd_p10=round(g.vpd.quantile(.1), 2), vpd_p90=round(g.vpd.quantile(.9), 2))
        for w in WIDTHS: row[f'pct_vpd_within_{w:.2f}'] = pct((g.vpd - cen).abs() <= w)
        row['pct_vpd_above_band_0.15'] = pct(g.vpd > cen + 0.15); row['pct_vpd_below_band_0.15'] = pct(g.vpd < cen - 0.15)
        tl = c['temp_lit'] if lit else c['temp_dark']
        row['pct_temp_in_yard_band'] = pct((g.temp >= tl[0]) & (g.temp <= tl[1]))
        row['pct_rh_in_yard_band'] = pct((g.rh >= c['rh_yard'][0]) & (g.rh <= c['rh_yard'][1]))
        row['temp_mean'] = round(g.temp.mean(), 2); row['rh_mean'] = round(g.rh.mean(), 2)
        # at-the-time targets (agent regimes only)
        t = g.dropna(subset=['v_lo'])
        if len(t) > 0.5 * n:
            row['pct_vpd_in_at_time_band'] = pct((t.vpd >= t.v_lo) & (t.vpd <= t.v_hi))
            cc = (t.v_lo + t.v_hi) / 2; row['pct_vpd_within_0.15_of_at_time_center'] = pct((t.vpd - cc).abs() <= 0.15)
            row['pct_temp_in_at_time_band'] = pct((t.temp >= t.t_lo) & (t.temp <= t.t_hi)); row['pct_rh_in_at_time_band'] = pct((t.rh >= t.rh_lo) & (t.rh <= t.rh_hi))
        row['mins_rh_over_cap'] = int((g.rh > c['rh_cap']).sum())
        # confounders
        row['room_temp_f'] = round(g.room_temp_f.mean(), 2); row['wx_temp_f'] = round(g.wx_temp_f.mean(), 2); row['room_rh'] = round(g.room_rh_pct.mean(), 1)
        # episodes
        def epsel(e):
            if not len(e): return e
            m = (e.regime == reg) & (e.lit == lit)
            if era is not None: m &= (e.era == era)
            return e[m]
        valid_total = int(((d.regime == reg) & d.valid & ((d.era == era) if era is not None else True)).sum()) or 1
        for nm, e in (('vpd_high_gt_c+0.30', ep_hi), ('vpd_low_lt_c-0.30', ep_lo), ('rh_over_cap', ep_cap)):
            e = epsel(e); row[f'ep_{nm}_per_valid_day'] = round(len(e) * 1440 / valid_total, 2)
            row[f'ep_{nm}_median_min'] = float(e.minutes.median()) if len(e) else 0.0; row[f'ep_{nm}_max_min'] = int(e.minutes.max()) if len(e) else 0
        rows.append(row)
    return pd.DataFrame(rows)

def cycling(d, tent, groupcols):
    cols = {'4x4': {'p2_exhaust': 'out2_exhaust_speed', 'p5_canopy': 'out5_canopy_fan_speed', 'p3_heater_speed': 'out3_heater_speed'},
            '2x2': {'fan_speed': 'exhaust_speed', 'mist_level': 'hum_mist'}}[tent]
    rows = []
    for reg, g in d[d.regime != 'PRE_FLIP_EXCLUDED'].groupby('regime'):
        vm = len(g); row = dict(tent=tent, regime=reg, minutes=vm)
        for nm, c in cols.items():
            s = g[c]; ok = s.notna(); chg = (s[ok].diff().abs() > 0).sum()
            row[f'{nm}_changes_per_day'] = round(chg * 1440 / max(ok.sum(), 1), 1) if ok.sum() > 1000 else np.nan
        rows.append(row)
    return pd.DataFrame(rows)

# ---------------------------------------------------------------- blocks, matched, regression
def blocks(d, tent, lit):
    c = CFG[tent]; shift = c['on_h'] if lit else c['off_h']
    g = d[(d.lit == lit)].copy(); g['bid'] = (g.index - pd.Timedelta(hours=shift)).date
    rows = []
    for b, x in g.groupby('bid'):
        v = x[x.valid]
        if len(v) < c['rho_min_lit' if lit else 'rho_min_dark']: continue
        reg = v.regime.value_counts()
        if reg.iloc[0] / len(v) < 0.9: continue
        rows.append(dict(tent=tent, state='lit' if lit else 'dark', block=str(b), regime=reg.index[0], era=v.era.value_counts().index[0], n=len(v),
                         vpd_mean=v.vpd.mean(), mad=(v.vpd - c['vpd_center']).abs().mean(), in015=((v.vpd - c['vpd_center']).abs() <= 0.15).mean() * 100,
                         in010=((v.vpd - c['vpd_center']).abs() <= 0.10).mean() * 100, rh_over_cap_min=int((v.rh > c['rh_cap']).sum()),
                         room_t=v.room_temp_f.mean(), wx_t=v.wx_temp_f.mean(), room_rh=v.room_rh_pct.mean()))
    return pd.DataFrame(rows)

def boot_diff(a, b, n=5000):
    a = np.asarray(a); b = np.asarray(b)
    if len(a) < 2 or len(b) < 2: return np.nan, np.nan, np.nan
    ds = [RNG.choice(a, len(a)).mean() - RNG.choice(b, len(b)).mean() for _ in range(n)]
    return a.mean() - b.mean(), np.percentile(ds, 2.5), np.percentile(ds, 97.5)

def matched(B, ag_regimes, ctrl_regime, val, caliper=1.0):
    A = B[B.regime.isin(ag_regimes)].dropna(subset=['room_t', 'wx_t']); C = B[B.regime == ctrl_regime].dropna(subset=['room_t', 'wx_t'])
    if len(A) < 2 or len(C) < 2: return dict(n_agent=len(A), n_ctrl=len(C), note='too few blocks')
    allx = pd.concat([A, C]); sd = allx[['room_t', 'wx_t']].std().replace(0, 1)
    diffs = []; used = []
    for _, r in A.iterrows():
        dist = np.sqrt((((C.room_t - r.room_t) / sd.room_t) ** 2) + (((C.wx_t - r.wx_t) / sd.wx_t) ** 2))
        j = dist.idxmin()
        if dist[j] <= caliper: diffs.append(r[val] - C.loc[j, val]); used.append(C.loc[j, 'block'])
    diffs = np.array(diffs)
    if len(diffs) < 2: return dict(n_agent=len(A), n_ctrl=len(C), n_matched=len(diffs), note='too few matches')
    bs = [RNG.choice(diffs, len(diffs)).mean() for _ in range(5000)]
    return dict(n_agent=len(A), n_ctrl=len(C), n_matched=len(diffs), n_distinct_ctrl_used=len(set(used)), mean_diff=float(diffs.mean()), ci_lo=float(np.percentile(bs, 2.5)), ci_hi=float(np.percentile(bs, 97.5)))

def ols(B, ag_regimes, ctrl_regime, val):
    S = B[B.regime.isin(ag_regimes + [ctrl_regime])].dropna(subset=['room_t', 'wx_t', val]).copy()
    if len(S) < 8: return dict(note='too few blocks', n=len(S))
    X = np.c_[np.ones(len(S)), S.regime.isin(ag_regimes).astype(float), S.room_t - S.room_t.mean(), S.wx_t - S.wx_t.mean()]; y = S[val].values
    beta, *_ = np.linalg.lstsq(X, y, rcond=None); res = y - X @ beta
    XtXi = np.linalg.inv(X.T @ X); meat = X.T @ np.diag(res ** 2) @ X; V = XtXi @ meat @ XtXi * len(S) / (len(S) - X.shape[1]); se = np.sqrt(np.diag(V))
    return dict(n=len(S), agent_effect=float(beta[1]), se=float(se[1]), ci_lo=float(beta[1] - 1.96 * se[1]), ci_hi=float(beta[1] + 1.96 * se[1]), room_t_slope=float(beta[2]), wx_t_slope=float(beta[3]))

# ---------------------------------------------------------------- covariate-standardised comparison
def standardised(d, tent, lit, ag_mask, ctrl_regime='CTRL_ONLY', n=2000):
    c = CFG[tent]; cen = c['vpd_center']
    x = d[d.valid & (d.lit == lit)].copy()
    x['wxb'] = pd.cut(x.wx_temp_f, [-99, 40, 50, 99]); x['rmb'] = pd.cut(x.room_temp_f, [-99, 72, 99])
    x['strat'] = x.wxb.astype(str) + '|' + x.rmb.astype(str)
    x['in015'] = ((x.vpd - cen).abs() <= 0.15).astype(float); x['ad'] = (x.vpd - cen).abs()
    x['day'] = (x.index - pd.Timedelta(hours=c['on_h'] if lit else c['off_h'])).date
    A = x[ag_mask.reindex(x.index).fillna(False)]; C = x[x.regime == ctrl_regime]
    def est(A, C):
        out = {}
        w = A.strat.value_counts(normalize=True); sc = C.groupby('strat')[['in015', 'ad']].mean()
        ok = [k for k in w.index if k in sc.index]
        if not ok: return None
        ww = w[ok] / w[ok].sum()
        cov = float(w[ok].sum())
        return dict(agent_in015=A[A.strat.isin(ok)].in015.mean() * 100, ctrl_in015_std=(sc.loc[ok, 'in015'] * ww).sum() * 100, agent_mad=A[A.strat.isin(ok)].ad.mean(), ctrl_mad_std=(sc.loc[ok, 'ad'] * ww).sum(), agent_mix_covered=cov)
    pt = est(A, C)
    if pt is None: return dict(note='no overlapping strata')
    ad = A.day.unique(); cd = C.day.unique(); bs = []
    for _ in range(n):
        a2 = pd.concat([A[A.day == k] for k in RNG.choice(ad, len(ad))]); c2 = pd.concat([C[C.day == k] for k in RNG.choice(cd, len(cd))])
        e = est(a2, c2)
        if e: bs.append((e['agent_in015'] - e['ctrl_in015_std'], e['agent_mad'] - e['ctrl_mad_std']))
    bs = np.array(bs)
    pt.update(diff_in015=pt['agent_in015'] - pt['ctrl_in015_std'], diff_in015_lo=np.percentile(bs[:, 0], 2.5), diff_in015_hi=np.percentile(bs[:, 0], 97.5),
              diff_mad=pt['agent_mad'] - pt['ctrl_mad_std'], diff_mad_lo=np.percentile(bs[:, 1], 2.5), diff_mad_hi=np.percentile(bs[:, 1], 97.5), n_agent_days=len(ad), n_ctrl_days=len(cd), n_agent_min=len(A), n_ctrl_min=len(C))
    return pt

# ---------------------------------------------------------------- night RH spike
def night_spikes(d, tent):
    """RH rise after lights-off (5-min rolling median to ignore single-minute sensor spikes).
    base = mean RH in 15 min before lights-off; peak = max in first 120 min of dark; spike if peak-base >= 3 pts.
    half-recovery = minutes from peak until RH <= base + 0.5*(peak-base); censored if never within the rest of the dark period."""
    c = CFG[tent]; rows = []; rh = d.rh.rolling(5, center=True, min_periods=3).median()
    dark_len = ((c['on_h'] - c['off_h']) % 24) if c['on_h'] > c['off_h'] else ((c['on_h'] - c['off_h']) % 24)
    dark_len = (c['on_h'] - c['off_h']) % 24  # hours of dark: 4x4 12 (05->17); 2x2 6 (23->05)
    dark_len = 12 if tent == '4x4' else 6
    flips = d.index[(~d.lit) & d.lit.shift(1, fill_value=False)]
    for f in flips:
        pre = rh.loc[f - pd.Timedelta(minutes=15): f - pd.Timedelta(minutes=1)].dropna()
        post = rh.loc[f: f + pd.Timedelta(minutes=119)]; dark = rh.loc[f: f + pd.Timedelta(hours=dark_len) - pd.Timedelta(minutes=1)]
        reg = d.regime.get(f)
        if len(pre) < 10 or post.notna().sum() < 90 or reg in (None, 'PRE_FLIP_EXCLUDED'): continue
        base = pre.mean(); pt = post.idxmax(); pk = post.max(); delta = pk - base; rec = np.nan; cens = False
        if delta >= 3:
            after = dark.loc[pt:].dropna(); ok = after[after <= base + 0.5 * delta]
            if len(ok): rec = (ok.index[0] - pt).total_seconds() / 60
            else: cens = True
        rows.append(dict(tent=tent, flip=f.isoformat(), regime=reg, rh_before=base, rh_peak_120=pk, delta=delta, minutes_to_peak=int((pt - f).total_seconds() / 60), half_recovery_min=rec, censored_no_recovery=cens, spike=delta >= 3))
    return pd.DataFrame(rows)

# ---------------------------------------------------------------- activity
def activity():
    a = pd.read_csv(f'{IN}/decisions.csv'); a['ts'] = pd.to_datetime(a.ts_local, utc=True, errors='coerce').dt.tz_convert(ET)
    b = pd.read_csv(f'{IN}/decisions2x2.csv'); b['ts'] = pd.to_datetime(b.ts_local, utc=True, errors='coerce').dt.tz_convert(ET)
    ap = a[(a['mode'] == 'apply') & a.ts.notna()]
    A = ap.groupby(ap.ts.dt.date).agg(cycles=('ts', 'size'), writes=('applied', lambda s: (s == 'yes').sum()),
                                      p2_dir_up=('p2_suggest', lambda s: (s == 'up').sum()), p2_dir_down=('p2_suggest', lambda s: (s == 'down').sum()),
                                      p2_held_on_auto=('limit_notes', lambda s: s.fillna('').str.contains('held: on controller Auto').sum()))
    bp = b[(b['mode'] == 'apply') & b.ts.notna()]
    B = bp.groupby(bp.ts.dt.date).agg(cycles=('ts', 'size'), writes=('applied', lambda s: (s == 'yes').sum()), stale_hold=('limit_notes', lambda s: s.fillna('').str.contains('stale').sum()),
                                      hum_up=('hum_action', lambda s: (s == 'up').sum()), hum_down=('hum_action', lambda s: (s == 'down').sum()), fan_up=('action', lambda s: (s == 'up').sum()), fan_down=('action', lambda s: (s == 'down').sum()))
    return A, B

# ================================================================ main
if __name__ == '__main__':
    ev = parse_log(f'{IN}/live.log'); res = {}; allm = []; allc = []; allspk = []; allB = []
    D = {}
    for tent in ('4x4', '2x2'):
        d = load(tent); d['regime'], d['era'] = regimes(d, tent); d = add_targets(d, tent, ev); D[tent] = d
        # timeline of regimes
        tl = d.assign(seg=(d.regime != d.regime.shift()).cumsum()).groupby('seg').agg(regime=('regime', 'first'), start=('regime', lambda s: s.index[0]), end=('regime', lambda s: s.index[-1]), minutes=('valid', 'size'), valid_minutes=('valid', 'sum'))
        tl['tent'] = tent; tl.to_csv(f'{OUT}/timeline_{tent}.csv', index=False)
        m = metrics(d, tent, ['regime', 'lit']); m['view'] = 'by_regime'; allm.append(m)
        m2 = metrics(d[d.regime.isin(['AGENT', 'STALE_HOLD', 'CTRL_P2_AUTO'])], tent, ['regime', 'lit', 'era']); m2['view'] = 'by_regime_era'; allm.append(m2)
        allc.append(cycling(d, tent, ['regime']))
        spk = night_spikes(d, tent); allspk.append(spk)
        B = pd.concat([blocks(d, tent, True), blocks(d, tent, False)]); allB.append(B)
    M = pd.concat(allm); M.to_csv(f'{OUT}/metrics_by_regime.csv', index=False)
    C = pd.concat(allc); C.to_csv(f'{OUT}/cycling.csv', index=False)
    S = pd.concat(allspk); S.to_csv(f'{OUT}/night_spikes.csv', index=False)
    Sg = S.groupby(['tent', 'regime']).agg(nights=('flip', 'size'), spike_share=('spike', 'mean'), median_delta=('delta', 'median'), median_half_recovery_min_recovered_only=('half_recovery_min', 'median'), spikes_never_recovered=('censored_no_recovery', 'sum'), mean_peak_rh=('rh_peak_120', 'mean')).round(2)
    Sg.to_csv(f'{OUT}/night_spikes_summary.csv')
    BL = pd.concat(allB); BL.to_csv(f'{OUT}/blocks.csv', index=False)
    A, B2 = activity(); A.to_csv(f'{OUT}/activity_4x4_by_day.csv'); B2.to_csv(f'{OUT}/activity_2x2_by_day.csv')
    # comparisons
    comp = []
    for tent, ctrl in (('4x4', 'CTRL_ONLY'), ('2x2', 'CTRL_ONLY')):
        for state in ('lit', 'dark'):
            Bt = BL[(BL.tent == tent) & (BL.state == state)]
            groups = {'AGENT': ['AGENT']}
            if tent == '4x4': groups['AGENT_E4_since_Dec4_2047'] = None; groups['CTRL_P2_AUTO_in_agent_era'] = ['CTRL_P2_AUTO']
            for gname, regs in groups.items():
                if gname == 'AGENT_E4_since_Dec4_2047':
                    Bsub = Bt[~((Bt.regime == 'AGENT') & (Bt.era != 'E4'))]; regs = ['AGENT']
                else: Bsub = Bt
                for val in ('in015', 'mad', 'vpd_mean'):
                    a = Bsub[Bsub.regime.isin(regs)][val]; b = Bt[Bt.regime == ctrl][val]
                    d0, lo, hi = boot_diff(a, b)
                    mt = matched(Bsub, regs, ctrl, val); rg = ols(Bsub, regs, ctrl, val)
                    comp.append(dict(tent=tent, state=state, group=gname, metric=val, n_group=len(a), n_ctrl=len(b), group_mean=a.mean(), ctrl_mean=b.mean(), raw_diff=d0, raw_ci_lo=lo, raw_ci_hi=hi,
                                     **{f'matched_{k}': v for k, v in mt.items()}, **{f'ols_{k}': v for k, v in rg.items()}))
    pd.DataFrame(comp).to_csv(f'{OUT}/comparisons.csv', index=False)
    std = []
    for tent in ('4x4', '2x2'):
        d = D[tent]
        sets = {'AGENT_all': d.regime == 'AGENT'}
        if tent == '4x4': sets['AGENT_E4_since_Dec4_2047'] = (d.regime == 'AGENT') & (d.era == 'E4'); sets['CTRL_P2_AUTO_in_agent_era'] = d.regime == 'CTRL_P2_AUTO'
        else: sets['AGENT_E3_since_Dec4_1109'] = (d.regime == 'AGENT') & (d.era == 'E3')
        for nm, mk in sets.items():
            for lit in (True, False):
                r = standardised(d, tent, lit, mk); std.append(dict(tent=tent, group=nm, state='lit' if lit else 'dark', **r))
    pd.DataFrame(std).to_csv(f'{OUT}/standardised_comparison.csv', index=False)
    # README reconcile
    rec = []
    for tent, band, label in (('4x4', (1.1, 1.3), '4x4 lit VPD 1.1-1.3'), ('2x2', (0.9, 1.1), '2x2 VPD 0.9-1.1')):
        d = D[tent]; end = d.index.max()
        for nm, start in (('last 7d (to table end %s)' % end.strftime('%m-%d %H:%M'), end - pd.Timedelta(days=7)), ('since Dec 4 21:00', T('2026-12-04 21:00'))):
            g = d[(d.index > start) & d.valid]
            for vcol in (('vpd',) if tent == '4x4' else ('vpd_raw', 'vpd')):
                for lm in ('table lights_on col', 'schedule lit'):
                    gg = g[(g.lights_on == 1)] if lm.startswith('table') else g[g.lit]
                    gg = gg[gg[vcol].notna()]
                    rec.append(dict(item=label, window=nm, vpd_col=vcol + (' (stored/raw)' if vcol == 'vpd_raw' else (' (corrected T-1.5F)' if tent == '2x2' else '')), light_def=lm, n=len(gg),
                                    pct_in_band=pct((gg[vcol] >= band[0]) & (gg[vcol] <= band[1])), mean_vpd=round(gg[vcol].mean(), 3)))
    pd.DataFrame(rec).to_csv(f'{OUT}/readme_reconcile.csv', index=False)
    print('done')
