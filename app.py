"""Monitoring de capteurs LoRaWAN : TTN -> Supabase -> Streamlit.

Sans secrets configurés, l'app démarre avec des données simulées.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import plotly.graph_objects as go
import seaborn as sns
import streamlit as st

# ───────────────────────────── Réglages ─────────────────────────────
TZ = "Europe/Brussels"
HISTORY_DAYS = 90        # historique gardé en mémoire
MAX_ROWS = 100_000       # garde-fou mémoire
PAGE = 1000              # Supabase renvoie 1000 lignes max par requête
REFRESH = "60s"

PERIODS = {"6 h": 6, "24 h": 24, "7 j": 168, "30 j": 720, "90 j": 2160}
# Pas de regroupement des courbes selon la période (None = points bruts)
STEP = {6: None, 24: None, 168: "30min", 720: "2h", 2160: "6h"}

# champ du payload -> (libellé, unité, décimales). Un champ absent d'ici est
# quand même affiché, sous son nom brut. Ajoute l'unité de luminosité ici.
FIELDS = {
    "temperature": ("Température", "°C", 1),
    "humidite": ("Humidité", "%", 1),
    "luminosite": ("Luminosité", "", 1),
    "vibration": ("Vibration", "", 0),
    "vibrations": ("Vibrations", "", 0),
    "batterie": ("Batterie", "V", 2),
    "rssi": ("RSSI", "dBm", 0),
    "snr": ("SNR", "dB", 1),
}
# SNR minimal démodulable par spreading factor (SX127x, BW 125 kHz)
SNR_FLOOR = {7: -7.5, 8: -10, 9: -12.5, 10: -15, 11: -17.5, 12: -20}

SERIES = {
    "light": ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"],
    "dark": ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
}
INK = {
    "light": dict(text="#17202b", muted="#5b6675", grid="#e6eaef", bg="#ffffff", mid="#efefef"),
    "dark": dict(text="#e4e8ee", muted="#9aa5b4", grid="#262d37", bg="#0f1319", mid="#383838"),
}
RAMP = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]
BASE = ["id", "received_at", "device_id", "f_cnt", "rssi", "snr", "gateway_id", "sf"]

st.set_page_config(page_title="Monitoring LoRaWAN", page_icon=":material/sensors:", layout="wide",
                   initial_sidebar_state=340)
MODE = "dark" if st.context.theme.type == "dark" else "light"
C = INK[MODE]


# ───────────────────────────── Données ─────────────────────────────
def has_secrets() -> bool:
    try:
        return "SUPABASE_URL" in st.secrets and "SUPABASE_SECRET_KEY" in st.secrets
    except Exception:  # aucun fichier secrets.toml
        return False


def to_frame(rows: list[dict]) -> pd.DataFrame:
    """Transforme les lignes Supabase en tableau : une colonne par mesure."""
    df = pd.DataFrame(rows)
    values = pd.json_normalize([p or {} for p in df.pop("payload")], sep=".")
    values.columns = [f"payload.{c}" if c in df.columns else c for c in values.columns]
    for c in values.columns:
        kinds = values[c].dropna().map(type)
        if len(kinds) and kinds.isin([bool, np.bool_]).all():
            values[c] = values[c].map({True: 1.0, False: 0.0})
        elif not len(kinds):
            values[c] = np.nan
    df = pd.concat([df, values], axis=1)
    when = pd.to_datetime(df["received_at"], format="ISO8601", utc=True)
    df["received_at"] = when.dt.tz_convert(TZ).dt.tz_localize(None)  # heure belge
    for c in ("rssi", "snr", "sf", "f_cnt"):
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


class Store:
    """Garde l'historique en mémoire et ne télécharge que les nouveaux messages.

    Indispensable en gratuit : tout recharger chaque minute épuiserait le
    quota de transfert de Supabase.
    """

    def __init__(self) -> None:
        from supabase import create_client
        self.db = create_client(st.secrets["SUPABASE_URL"], st.secrets["SUPABASE_SECRET_KEY"])
        self.df, self.last_id = pd.DataFrame(), 0
        self.checked, self.error = datetime.min, None
        self.lock = threading.Lock()

    def refresh(self) -> pd.DataFrame:
        with self.lock:
            if datetime.now() - self.checked < timedelta(seconds=30):
                return self.df
            try:
                self._pull()
                self.error = None
            except Exception as e:  # réseau coupé, clé refusée... : on garde l'existant
                self.error = f"{type(e).__name__}: {e}"
            self.checked = datetime.now()
            return self.df

    def _pull(self) -> None:
        since = (datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)).isoformat()
        rows, cursor = [], self.last_id
        while len(rows) < MAX_ROWS:
            page = (self.db.table("uplinks").select(",".join(BASE + ["payload"]))
                    .gt("id", cursor).gte("received_at", since)
                    .order("id").limit(PAGE).execute().data)
            if not page:
                break
            rows += page
            cursor = page[-1]["id"]
            if len(page) < PAGE:
                break
        if rows:
            df = pd.concat([self.df, to_frame(rows)], ignore_index=True)
            limit = df["received_at"].max() - pd.Timedelta(days=HISTORY_DAYS)
            self.df = df[df["received_at"] >= limit].sort_values("received_at", ignore_index=True)
            self.last_id = cursor


@st.cache_resource(show_spinner="Chargement de l'historique…")
def store() -> Store:
    return Store()


@st.cache_data(ttl=60)
def simulate() -> pd.DataFrame:
    rng = np.random.default_rng(4)
    now = pd.Timestamp.now(tz="UTC")
    rows = []
    for k, (dev, ago) in enumerate([("noeud-1", 2), ("noeud-2", 3)]):
        times = pd.date_range(end=now - pd.Timedelta(minutes=ago), periods=9 * 288, freq="5min")
        drift = np.cumsum(rng.normal(0, .03, len(times)))
        drift -= np.linspace(0, drift[-1], len(times))
        for i, t in enumerate(times):
            if rng.random() < .02 + .03 * k:
                continue
            h = (t.hour + 1 + t.minute / 60) % 24
            sun = max(0, np.sin((h - 8) / 9 * np.pi)) if 8 < h < 17 else 0
            hum = 43 - 5 * sun + 1.5 * drift[i] + rng.normal(0, .3) - 14 * k
            rows.append(dict(
                id=len(rows) + 1, received_at=t.isoformat(), device_id=dev, f_cnt=i,
                rssi=round(-82 - 21 * k + rng.normal(0, 3)), snr=round(8.5 - 7 * k + rng.normal(0, 1.4), 1),
                gateway_id="gw-demo", sf=7 + 2 * k,
                payload=dict(
                    temperature=round(16.5 - 2 * k + 3.5 * sun + drift[i] + rng.normal(0, .08), 2),
                    humidite=round(hum, 1) if hum >= 30 else None,
                    humidite_etat="ok" if hum >= 30 else "<30",
                    luminosite=round(sun * 60 * (1 - .3 * k) * rng.uniform(.75, 1) + .1, 1),
                    vibration=int(rng.random() < (.12 if 9 < h < 18 else .01)))))
    return to_frame(rows).sort_values("received_at", ignore_index=True)


# ───────────────────────────── Calculs ─────────────────────────────
def field(name: str) -> tuple[str, str, int]:
    return FIELDS.get(name, (name.replace("_", " ").replace(".", " ").capitalize(), "", 1))


def titled(name: str) -> str:
    label, unit, _ = field(name)
    return f"{label} ({unit})" if unit else label


def show(value, name: str) -> str:
    _, unit, digits = field(name)
    return "—" if pd.isna(value) else f"{value:.{digits}f} {unit}".replace(".", ",").strip()


def is_event(name: str) -> bool:
    return name.startswith("vibration")


def measures_of(df: pd.DataFrame) -> list[str]:
    cols = [c for c in df.columns if c not in BASE
            and pd.api.types.is_numeric_dtype(df[c]) and df[c].notna().any()]
    order = list(FIELDS)
    return sorted(cols, key=lambda c: (order.index(c) if c in order else 99, c))


def interval_of(node: pd.DataFrame) -> pd.Timedelta:
    gap = node["received_at"].tail(200).diff().median()
    return gap if pd.notna(gap) and gap > pd.Timedelta(0) else pd.Timedelta(minutes=5)


def state_of(node: pd.DataFrame, now: pd.Timestamp) -> tuple[str, str, str]:
    age, step = now - node["received_at"].iloc[-1], interval_of(node)
    if age < 2.5 * step:
        return "En ligne", "green", ":material/check_circle:"
    if age < 6 * step:
        return "En retard", "orange", ":material/schedule:"
    return "Hors ligne", "red", ":material/error:"


def ago(delta: pd.Timedelta) -> str:
    minutes = max(0, int(delta.total_seconds() // 60))
    if minutes < 1:
        return "à l'instant"
    if minutes < 60:
        return f"il y a {minutes} min"
    if minutes < 2880:
        return f"il y a {minutes // 60} h {minutes % 60:02d}"
    return f"il y a {minutes // 1440} jours"


def delivery(node: pd.DataFrame) -> tuple[int, int]:
    """(messages reçus, messages perdus) d'après les trous du compteur f_cnt."""
    steps = node["f_cnt"].dropna().diff().dropna()
    return len(node), int((steps[steps > 1] - 1).sum())  # négatif = redémarrage du nœud


def resample(node: pd.DataFrame, col: str, step: str | None) -> pd.DataFrame:
    """Colonnes t, y, lo, hi. Les silences du capteur restent des trous."""
    s = node.set_index("received_at")[col].dropna()
    if s.empty:
        return pd.DataFrame(columns=["t", "y", "lo", "hi"])
    if step:
        g = s.resample(step).agg(["mean", "min", "max"])
        g.columns = ["y", "lo", "hi"]
        return g.rename_axis("t").reset_index()
    out = pd.DataFrame({"t": s.index, "y": s.values})
    out["lo"] = out["hi"] = out["y"]
    holes = out["t"].diff() > 3.5 * interval_of(node)
    blanks = pd.DataFrame({"t": out.loc[holes, "t"] - pd.Timedelta(seconds=1)})
    return pd.concat([out, blanks]).sort_values("t", ignore_index=True) if len(blanks) else out


# ───────────────────────────── Graphiques ─────────────────────────────
def rgba(color: str, a: float) -> str:
    return "rgba({},{},{},{})".format(*(int(color[i:i + 2], 16) for i in (1, 3, 5)), a)


def layout(fig: go.Figure, height: int, unit: str = "") -> go.Figure:
    axis = dict(automargin=True, gridcolor=C["grid"], zeroline=False, linecolor=C["grid"],
                tickfont=dict(color=C["muted"], size=12))
    fig.update_layout(
        height=height, margin=dict(l=8, r=8, t=8, b=8), separators=", ",
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=C["text"], size=13), showlegend=False, hovermode="x unified",
        hoverlabel=dict(bgcolor=C["bg"], bordercolor=C["grid"], font=dict(color=C["text"])))
    fig.update_xaxes(**axis, showgrid=False, showspikes=True, spikemode="across", spikethickness=1,
                     spikedash="solid", spikecolor=C["muted"], hoverformat="%d/%m %H:%M",
                     tickformatstops=[dict(dtickrange=[None, 86_399_999], value="%H:%M\n%d/%m"),
                                      dict(dtickrange=[86_400_000, None], value="%d/%m")])
    fig.update_yaxes(**axis, ticksuffix=f" {unit}" if unit else "", nticks=6)
    return fig


def timeseries(df: pd.DataFrame, col: str, colors: dict, step: str | None,
               limits: tuple[float, float] | None = None, height: int = 270) -> go.Figure:
    _, unit, digits = field(col)
    fig = go.Figure()
    for dev, color in colors.items():
        d = resample(df[df["device_id"] == dev], col, step)
        if d["y"].notna().sum() == 0:
            continue
        if step:  # bande min-max de chaque intervalle, morceau par morceau
            for _, part in d.groupby(d["y"].isna().cumsum()):
                part = part.dropna()
                if len(part) > 1:
                    fig.add_scatter(x=[*part["t"], *part["t"][::-1]], y=[*part["hi"], *part["lo"][::-1]],
                                    fill="toself", fillcolor=rgba(color, .16), line_width=0,
                                    mode="lines", hoverinfo="skip")
        fig.add_scatter(x=d["t"], y=d["y"], name=dev, mode="lines", connectgaps=False,
                        line=dict(color=color, width=2),
                        hovertemplate=f"%{{y:.{digits}f}} {unit}")
    if limits:
        ys = pd.concat([df[col].dropna()])
        pad = max(1.0, (ys.max() - ys.min()) * .25)
        for y, name in zip(limits, ("seuil bas", "seuil haut")):
            if ys.min() - pad <= y <= ys.max() + pad:  # un seuil lointain écraserait la courbe
                fig.add_hline(y=y, line=dict(color=C["muted"], width=1, dash="dash"),
                              annotation=dict(text=name, font=dict(color=C["muted"], size=11)),
                              annotation_position="top left")
    return layout(fig, height, unit)


def events(df: pd.DataFrame, col: str, colors: dict, bucket: str) -> go.Figure:
    """Nombre de messages signalant l'événement, par tranche de temps."""
    fig = go.Figure()
    for dev, color in colors.items():
        s = df[df["device_id"] == dev].set_index("received_at")[col]
        n = (s > 0).resample(bucket).sum()
        fig.add_bar(x=n.index, y=n.values, name=dev, marker=dict(color=color, cornerradius=3),
                    hovertemplate="%{y} messages")
    fig.update_layout(bargap=.2, bargroupgap=.05)
    fig = layout(fig, 270)
    fig.update_yaxes(rangemode="tozero", tickformat="d", nticks=5)
    return fig


def plot(fig: go.Figure, key: str) -> None:
    st.plotly_chart(fig, key=key, theme=None, config={"displayModeBar": False, "locale": "fr"})


def legend(colors: dict) -> None:
    """Une légende commune, au lieu d'une par graphique."""
    st.html("<div style='display:flex;flex-wrap:wrap;gap:6px 20px;font-size:.9rem'>" + "".join(
        f"<span><span style='display:inline-block;width:18px;height:3px;border-radius:2px;"
        f"background:{c};vertical-align:middle;margin-right:7px'></span>{st_escape(d)}</span>"
        for d, c in colors.items()) + "</div>")


def st_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def sns_axes(width: float = 7, height: float = 3.6):
    sns.set_theme(style="ticks", rc={
        "figure.facecolor": C["bg"], "axes.facecolor": C["bg"], "savefig.facecolor": C["bg"],
        "text.color": C["text"], "axes.labelcolor": C["muted"], "axes.edgecolor": C["grid"],
        "xtick.color": C["muted"], "ytick.color": C["muted"], "grid.color": C["grid"],
        "axes.grid": True, "axes.grid.axis": "y", "axes.axisbelow": True, "font.size": 10,
        "xtick.bottom": False, "ytick.left": False, "legend.frameon": False})
    fig, ax = plt.subplots(figsize=(width, height), layout="constrained")
    ax.spines[["top", "right", "left"]].set_visible(False)
    return fig, ax


def draw(fig) -> None:
    st.pyplot(fig)
    plt.close(fig)


# ───────────────────────────── Vues ─────────────────────────────
def node_card(node: pd.DataFrame, dev: str, color: str, now: pd.Timestamp, measures: list[str]) -> None:
    state, tint, icon = state_of(node, now)
    last = node.iloc[-1]
    hour_ago = node[node["received_at"] <= last["received_at"] - pd.Timedelta(minutes=55)]
    recent = node[node["received_at"] >= last["received_at"] - pd.Timedelta(hours=24)]
    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="center"):
            st.html(f"<div style='font-size:1.2rem;font-weight:600;border-left:4px solid {color};"
                    f"padding-left:10px'>{st_escape(dev)}</div>")
            st.badge(state, color=tint, icon=icon)
            st.caption(f"Dernier message {ago(now - last['received_at'])}")
        slots = st.columns(max(2, min(4, len(measures))))
        for i, col in enumerate(measures):
            with slots[i % len(slots)]:
                label = field(col)[0]
                if is_event(col):
                    count = int((recent[col] > 0).sum())
                    st.metric(label, "Oui" if last[col] > 0 else "Non",
                              f"{count} sur 24 h", delta_color="off", delta_arrow="off")
                    continue
                text = last.get(f"{col}_etat")
                if pd.isna(last[col]) and isinstance(text, str):
                    _, unit, _ = field(col)
                    st.metric(label, f"{text} {unit}".replace("<", "< ").strip(),
                              "hors plage", delta_color="off", delta_arrow="off")
                    continue
                delta = None
                if len(hour_ago) and pd.notna(last[col]) and pd.notna(hour_ago.iloc[-1][col]):
                    delta = round(float(last[col] - hour_ago.iloc[-1][col]), field(col)[2])
                spark = recent.set_index("received_at")[col].resample("30min").mean().dropna().round(2)
                st.metric(label, show(last[col], col),
                          None if delta is None else f"{delta:+.{field(col)[2]}f} en 1 h".replace(".", ","),
                          delta_color="off", chart_data=spark.tolist() if len(spark) > 2 else None)


def find_alerts(full: pd.DataFrame, chosen: list[str], now: pd.Timestamp, limits: dict) -> list[str]:
    out = []
    for dev in chosen:
        node = full[full["device_id"] == dev]
        last = node.iloc[-1]
        state, _, _ = state_of(node, now)
        if state != "En ligne":
            out.append(f"**{dev}** : {state.lower()}, dernier message {ago(now - last['received_at'])}")
        for col, (low, high) in limits.items():
            label, unit, _ = field(col)
            value, text = last.get(col), last.get(f"{col}_etat")
            if pd.notna(value) and not low <= value <= high:
                side = "sous le seuil bas" if value < low else "au-dessus du seuil haut"
                out.append(f"**{dev}** : {label.lower()} à {show(value, col)}, {side} "
                           f"({show(low if value < low else high, col)})")
            elif pd.isna(value) and isinstance(text, str) and text.startswith("<"):
                try:
                    if float(text[1:]) <= low:
                        out.append(f"**{dev}** : {label.lower()} inférieure à {text[1:].strip()} {unit}")
                except ValueError:
                    pass
    return out


def view_measures(df, colors, measures, step, limits) -> None:
    legend(colors)
    slots = st.columns(2, gap="medium")
    for i, col in enumerate(measures):
        with slots[i % 2]:
            if is_event(col):
                bucket, text = ("h", "par heure") if step is None else ("D", "par jour")
                st.markdown(f"**{titled(col)} : messages avec détection {text}**")
                plot(events(df, col, colors, bucket), f"ts-{col}")
            else:
                st.markdown(f"**{titled(col)}**")
                plot(timeseries(df, col, colors, step, limits.get(col)), f"ts-{col}")
    if step:
        names = {"30min": "30 minutes", "2h": "2 heures", "6h": "6 heures"}
        st.caption(f"Ligne : moyenne par tranche de {names[step]}. Bande claire : minimum et maximum.")


def view_analysis(df, colors, measures) -> None:
    numeric = [m for m in measures if not is_event(m)] or measures
    left, right = st.columns(2)
    col = left.selectbox("Mesure", numeric, format_func=lambda m: field(m)[0])
    having = [d for d in colors if df.loc[df["device_id"] == d, col].notna().sum() > 10]
    if not having:
        st.info("Pas assez de valeurs pour cette mesure sur la période. Choisis une période plus longue.")
        return
    dev = right.selectbox("Nœud (carte horaire et corrélations)", having)
    data = df[df["device_id"].isin(having)].dropna(subset=[col]).copy()
    data["heure"], data["jour"] = data["received_at"].dt.hour, data["received_at"].dt.normalize()
    palette = {d: colors[d] for d in having}
    a, b = st.columns(2, gap="medium")

    with a:
        st.markdown("**Profil d'une journée type**")
        fig, ax = sns_axes()
        sns.lineplot(data, x="heure", y=col, hue="device_id", hue_order=having, palette=palette, errorbar="sd",
                     linewidth=2, err_kws={"alpha": .15, "linewidth": 0}, ax=ax)
        ax.set(xlabel="Heure de la journée", ylabel=titled(col), xticks=range(0, 24, 3), xlim=(0, 23))
        ax.legend(title=None, loc="lower center", bbox_to_anchor=(.5, 1), ncols=4)
        draw(fig)
        st.caption("Moyenne par heure. Bande claire : un écart-type.")
    with b:
        st.markdown("**Répartition des valeurs**")
        fig, ax = sns_axes()
        sns.histplot(data, x=col, hue="device_id", hue_order=having, palette=palette, bins=40, element="step",
                     stat="percent", common_norm=False, alpha=.25, linewidth=1.8, ax=ax)
        ax.set(xlabel=titled(col), ylabel="Part des messages (%)")
        sns.move_legend(ax, "lower center", bbox_to_anchor=(.5, 1), ncols=4, title=None)
        draw(fig)
        st.caption("Deux nœuds bien séparés mesurent des ambiances différentes.")

    one = data[data["device_id"] == dev]
    with a:
        st.markdown(f"**Carte horaire de {dev}**")
        grid = one.pivot_table(index="jour", columns="heure", values=col, aggfunc="mean").tail(31)
        grid = grid.reindex(columns=range(24))
        grid.index = [d.strftime("%d/%m") for d in grid.index]
        fig, ax = sns_axes(height=max(2.6, .27 * len(grid) + 1.2))
        ax.grid(False)
        cmap = sns.blend_palette(RAMP if MODE == "light" else RAMP[::-1], as_cmap=True)
        sns.heatmap(grid, cmap=cmap, linewidths=1.2, linecolor=C["bg"], ax=ax,
                    cbar_kws={"label": titled(col), "pad": .02})
        ax.collections[0].colorbar.outline.set_visible(False)
        ax.set(xlabel="Heure de la journée", ylabel="")
        ax.tick_params(axis="both", rotation=0)
        draw(fig)
        st.caption("Une case par heure. Case vide : aucune valeur reçue.")
    with b:
        st.markdown(f"**Corrélations de {dev}**")
        node = df[df["device_id"] == dev]
        cols = [c for c in [*measures, "rssi", "snr"] if node[c].notna().sum() > 10 and node[c].nunique() > 1]
        if len(cols) < 2:
            st.info("Il faut au moins deux mesures qui varient.")
            return
        corr = (node[cols].corr().round(2) + 0.0).rename(index=lambda c: field(c)[0], columns=lambda c: field(c)[0])
        fig, ax = sns_axes(height=max(3.4, .5 * len(cols) + 1))
        ax.grid(False)
        cmap = sns.blend_palette(["#1b64be", C["mid"], "#dc3c3d"], as_cmap=True)
        sns.heatmap(corr, mask=np.triu(np.ones_like(corr, dtype=bool)), vmin=-1, vmax=1, cmap=cmap,
                    annot=True, fmt=".2f", linewidths=2, linecolor=C["bg"], ax=ax, annot_kws={"size": 10},
                    cbar_kws={"label": "Corrélation", "pad": .02})
        ax.collections[0].colorbar.outline.set_visible(False)
        ax.set_xticks(ax.get_xticks()[:-1], ax.get_xticklabels()[:-1], rotation=30, ha="right")
        ax.set_yticks(ax.get_yticks()[1:], ax.get_yticklabels()[1:], rotation=0)
        draw(fig)
        st.caption("+1 : évoluent ensemble. −1 : évoluent à l'opposé. 0 : aucun lien linéaire.")


def view_radio(df, colors, step) -> None:
    rows = []
    for dev in colors:
        node = df[df["device_id"] == dev]
        if node.empty:
            continue
        got, lost = delivery(node)
        margin = (node["snr"] - node["sf"].map(SNR_FLOOR)).median()
        rows.append({"Nœud": dev, "Reçus": got, "Perdus": lost, "Taux de réception": 100 * got / (got + lost),
                     "RSSI médian": node["rssi"].median(), "SNR médian": node["snr"].median(),
                     "Marge": margin, "SF": ", ".join(f"SF{int(s)}" for s in sorted(node["sf"].dropna().unique())),
                     "Passerelles": node["gateway_id"].nunique()})
    st.dataframe(pd.DataFrame(rows), hide_index=True, column_config={
        "Taux de réception": st.column_config.ProgressColumn(
            format="%.1f %%", min_value=0, max_value=100, color="primary",
            help="Messages reçus / émis, d'après les trous du compteur f_cnt"),
        "RSSI médian": st.column_config.NumberColumn(format="%.0f dBm"),
        "SNR médian": st.column_config.NumberColumn(format="%.1f dB"),
        "Marge": st.column_config.NumberColumn(
            "Marge de liaison", format="%.1f dB",
            help="SNR médian moins le SNR minimal du spreading factor. Sous 5 dB, la liaison est fragile.")})
    legend(colors)
    a, b = st.columns(2, gap="medium")
    for slot, col in ((a, "rssi"), (b, "snr")):
        with slot:
            st.markdown(f"**{titled(col)}**")
            plot(timeseries(df, col, colors, step), f"radio-{col}")
    with a:
        st.markdown("**Messages reçus par jour**" if step else "**Messages reçus par heure**")
        fig = go.Figure()
        for dev, color in colors.items():
            n = df[df["device_id"] == dev].set_index("received_at").resample("D" if step else "h").size()
            fig.add_bar(x=n.index, y=n.values, name=dev, marker=dict(color=color, cornerradius=3),
                        hovertemplate="%{y} messages")
        fig.update_layout(bargap=.25, bargroupgap=.08)
        plot(layout(fig, 270), "radio-count")
    with b:
        st.markdown("**Qualité du signal : RSSI et SNR**")
        fig, ax = sns_axes(height=3.3)
        sample = df.dropna(subset=["rssi", "snr"])
        sample = sample.sample(min(len(sample), 2500), random_state=0)
        sns.scatterplot(sample, x="rssi", y="snr", hue="device_id", hue_order=list(colors), palette=colors, s=22, alpha=.45,
                        linewidth=0, ax=ax)
        ax.set(xlabel="RSSI (dBm)", ylabel="SNR (dB)")
        ax.legend(title=None, loc="lower center", bbox_to_anchor=(.5, 1), ncols=4)
        draw(fig)


def view_table(df, measures) -> None:
    stats = df.groupby("device_id")[measures].agg(["min", "mean", "max"]).stack(level=0, future_stack=True)
    stats = stats.dropna(how="all").reset_index()
    stats.columns = ["Nœud", "Mesure", "Minimum", "Moyenne", "Maximum"]
    stats["Mesure"] = stats["Mesure"].map(titled)
    st.markdown("**Résumé de la période**")
    st.dataframe(stats, hide_index=True, column_config={
        c: st.column_config.NumberColumn(format="%.2f") for c in ("Minimum", "Moyenne", "Maximum")})
    st.markdown("**Messages**")
    table = df.sort_values("received_at", ascending=False).drop(columns="id")
    st.dataframe(table.head(5000), hide_index=True, column_config={
        "received_at": st.column_config.DatetimeColumn("Reçu le", format="DD/MM/YYYY HH:mm:ss"),
        "device_id": "Nœud", "f_cnt": "Compteur", "gateway_id": "Passerelle", "sf": "SF",
        **{c: titled(c) for c in [*measures, "rssi", "snr"]}})
    if len(table) > 5000:
        st.caption(f"5 000 lignes affichées sur {len(table)}. Le CSV contient tout.")
    st.download_button("Télécharger en CSV", table.to_csv(index=False, sep=";", decimal=",").encode("utf-8-sig"),
                       "capteurs_lorawan.csv", "text/csv", icon=":material/download:", on_click="ignore")


# ───────────────────────────── Page ─────────────────────────────
DEMO = not has_secrets()


def load() -> tuple[pd.DataFrame, str | None]:
    if DEMO:
        return simulate(), None
    try:
        s = store()
    except Exception as e:
        return pd.DataFrame(), f"{type(e).__name__}: {e}"
    return s.refresh(), s.error


full, error = load()
if full.empty:
    st.title("Monitoring LoRaWAN")
    if error:
        st.error("Connexion à Supabase impossible. Vérifie SUPABASE_URL et SUPABASE_SECRET_KEY dans les secrets.")
        st.code(error)
    else:
        st.warning("La table `uplinks` ne contient encore aucun message récent. Vérifie le webhook dans TTN.")
    if st.button("Réessayer"):
        st.cache_resource.clear()
        st.rerun()
    st.stop()

ALL = sorted(full["device_id"].unique())
with st.sidebar:
    st.header("Affichage")
    period = st.segmented_control("Période", list(PERIODS), default="24 h", required=True)
    chosen = st.multiselect("Nœuds", ALL, default=ALL[:8], max_selections=8)
    st.header("Seuils d'alerte")
    LIMITS = {}
    known = measures_of(full)
    if "temperature" in known:
        LIMITS["temperature"] = st.slider("Température (°C)", -20, 60, (5, 30))
    if "humidite" in known:
        LIMITS["humidite"] = st.slider("Humidité (%)", 0, 100, (30, 70))


@st.fragment(run_every=REFRESH)
def dashboard() -> None:
    full, error = load()
    now = pd.Timestamp.now(tz=TZ).tz_localize(None)
    # La couleur suit le nœud : filtrer ne la change pas (jusqu'à 8 nœuds)
    order = ALL if len(ALL) <= 8 else chosen
    colors = {d: SERIES[MODE][i] for i, d in enumerate(order) if d in chosen}

    with st.container(horizontal=True, vertical_alignment="bottom", horizontal_alignment="distribute"):
        st.header("Monitoring LoRaWAN", anchor=False)
        st.caption(f"Actualisé à {now:%H:%M:%S}", width="content")
    if DEMO:
        st.info("Données simulées. Ajoute SUPABASE_URL et SUPABASE_SECRET_KEY dans les secrets pour voir les vraies.")
    if error:
        st.warning("Supabase ne répond pas : les dernières données connues restent affichées.")
    if not colors:
        st.info("Choisis au moins un nœud dans la barre latérale.")
        return

    alerts = find_alerts(full, list(colors), now, LIMITS)
    if alerts:
        st.warning("  \n".join(alerts), icon=":material/warning:")

    slots = st.columns(min(2, len(colors)), gap="medium")
    for i, (dev, color) in enumerate(colors.items()):
        node = full[full["device_id"] == dev]
        own = [m for m in measures_of(full) if node[m].notna().any()
               or (f"{m}_etat" in node and node[f"{m}_etat"].notna().any())]
        with slots[i % len(slots)]:
            node_card(node, dev, color, now, own)

    hours = PERIODS[period]
    df = full[(full["received_at"] >= now - pd.Timedelta(hours=hours)) & full["device_id"].isin(colors)]
    view = st.segmented_control("Vue", ["Mesures", "Analyse", "Radio", "Données"], default="Mesures",
                                required=True, label_visibility="collapsed")
    if df.empty:
        st.info("Aucun message sur cette période. Choisis une période plus longue dans la barre latérale.")
        return
    measures = measures_of(df)
    if view != "Radio" and not measures:
        st.info("Aucune valeur décodée : vérifie le payload formatter dans TTN.")
    elif view == "Mesures":
        view_measures(df, colors, measures, STEP[hours], LIMITS)
    elif view == "Analyse":
        view_analysis(df, colors, measures)
    elif view == "Radio":
        view_radio(df, colors, STEP[hours])
    else:
        view_table(df, measures)


dashboard()
