"""実験用の特徴量(v3)。本番の features.py は変更せず、その結果に特徴量を足す。

すべて「そのレースより前のレースだけ」から計算する(未来の情報を混ぜない)。

追加する特徴量:
  prev_behind_per_km     前走の「勝ち馬とのタイム差(秒)」を距離(km)で割ったもの
  avg_behind_last3       直近3走の同指標の平均
  prev_finish_pct        前走の着順 / 前走の出走頭数
  prev_class_ord / class_change   前走のクラス、今走との差(昇級+・降級-)
  prev_distance / dist_change     前走の距離、今走との差(m)
  kinryo_change          前走からの斤量の変化
  same_cond_starts / same_cond_top3_rate   同じ芝ダ・同じ距離帯での過去の出走数・複勝率
  same_venue_starts / same_venue_top3_rate 同じ競馬場での過去の出走数・複勝率
  pair_starts / pair_top3_rate    同じ騎手との過去の出走数・複勝率
  jockey_changed         前走から騎手が変わったか(1=乗り替わり)
"""
import re

import numpy as np
import pandas as pd

from features import EXCLUDED_FINISH_POSITIONS, FEATURE_COLS, build_features

NEW_COLS = [
    "prev_behind_per_km", "avg_behind_last3", "prev_finish_pct",
    "prev_class_ord", "class_change", "prev_distance", "dist_change", "kinryo_change",
    "same_cond_starts", "same_cond_top3_rate",
    "same_venue_starts", "same_venue_top3_rate",
    "pair_starts", "pair_top3_rate", "jockey_changed",
]
FEATURE_COLS_V3 = FEATURE_COLS + NEW_COLS

CLASS_ORDER = {
    "新馬": 0, "未勝利": 1, "1勝クラス": 2, "2勝クラス": 3,
    "3勝クラス": 4, "オープン": 5, "GIII": 6, "GII": 7, "GI": 8,
}


def _parse_time(s):
    """'1:34.5' -> 94.5(秒)。パースできなければ NaN。"""
    if s is None or (isinstance(s, float) and np.isnan(s)):
        return np.nan
    m = re.match(r"^\s*(\d+):(\d+(?:\.\d+)?)\s*$", str(s))
    if m:
        return int(m.group(1)) * 60 + float(m.group(2))
    try:
        return float(s)
    except ValueError:
        return np.nan


def _prior_stats(df: pd.DataFrame, keys: list[str]) -> tuple[pd.Series, pd.Series]:
    """keys ごとの「このレースより前」の出走数と複勝率(df は日付順に並んでいること)。"""
    g = df.groupby(keys)
    n_prior = g.cumcount()
    cs_prior = g["is_top3"].cumsum() - df["is_top3"]
    rate = (cs_prior / n_prior.where(n_prior > 0)).astype(float)
    return n_prior.astype(float), rate


def build_extra_features(races_df: pd.DataFrame, results_df: pd.DataFrame) -> pd.DataFrame:
    raw = results_df.merge(races_df, on="race_id", how="left")
    raw = raw[raw["course_type"] != "障害"].copy()
    raw = raw[~raw["finish_position"].isin(EXCLUDED_FINISH_POSITIONS)].copy()

    raw["race_date_dt"] = pd.to_datetime(raw["race_date"], format="%Y%m%d")
    raw["finish_num"] = pd.to_numeric(raw["finish_position"], errors="coerce")
    raw["is_top3"] = (raw["finish_num"] <= 3).astype(int)
    raw["umaban"] = raw["umaban"].astype(int)

    # レース内の指標
    raw["time_sec"] = raw["time_str"].map(_parse_time)
    race_best = raw.groupby("race_id")["time_sec"].transform("min")
    raw["behind_per_km"] = (raw["time_sec"] - race_best) / (raw["distance_m"] / 1000.0)
    raw["field_size"] = raw.groupby("race_id")["umaban"].transform("count")
    raw["finish_pct"] = raw["finish_num"] / raw["field_size"]
    raw["class_ord"] = raw["race_class"].map(CLASS_ORDER)
    raw["venue_code"] = raw["race_id"].str[4:6]
    raw["dist_bucket"] = (raw["distance_m"] / 200.0).round()

    # 馬ごとに時系列で並べる
    raw = raw.sort_values(["horse_name", "race_date_dt", "race_id"]).reset_index(drop=True)
    g = raw.groupby("horse_name")

    raw["prev_behind_per_km"] = g["behind_per_km"].shift(1)
    raw["avg_behind_last3"] = g["behind_per_km"].transform(
        lambda s: s.shift(1).rolling(3, min_periods=1).mean()
    )
    raw["prev_finish_pct"] = g["finish_pct"].shift(1)
    raw["prev_class_ord"] = g["class_ord"].shift(1)
    raw["class_change"] = raw["class_ord"] - raw["prev_class_ord"]
    raw["prev_distance"] = g["distance_m"].shift(1)
    raw["dist_change"] = raw["distance_m"] - raw["prev_distance"]
    raw["kinryo_change"] = raw["kinryo"] - g["kinryo"].shift(1)

    raw["same_cond_starts"], raw["same_cond_top3_rate"] = _prior_stats(
        raw, ["horse_name", "course_type", "dist_bucket"]
    )
    raw["same_venue_starts"], raw["same_venue_top3_rate"] = _prior_stats(
        raw, ["horse_name", "venue_code"]
    )
    raw["pair_starts"], raw["pair_top3_rate"] = _prior_stats(raw, ["horse_name", "jockey"])

    prev_jockey = g["jockey"].shift(1)
    raw["jockey_changed"] = np.where(
        prev_jockey.isna(), np.nan, (raw["jockey"] != prev_jockey).astype(float)
    )

    return raw[["race_id", "umaban"] + NEW_COLS]


def build_features_v3(races_df: pd.DataFrame, results_df: pd.DataFrame) -> pd.DataFrame:
    base = build_features(races_df, results_df)
    extra = build_extra_features(races_df, results_df)
    out = base.merge(extra, on=["race_id", "umaban"], how="left", validate="one_to_one")
    return out.sort_values(["race_date_dt", "race_id"]).reset_index(drop=True)
