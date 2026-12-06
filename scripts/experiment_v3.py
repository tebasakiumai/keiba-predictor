"""実験3: 特徴量を足す(v3)と、市場なしモデルは1番人気に近づくか?

  B   市場なし・現行の特徴量(実験1と同じ)
  B3  市場なし・現行 + 新特徴量
  A3  全特徴量(オッズ・人気を含む) + 新特徴量(オッズ・人気には単調制約)
  基準: 1番人気

さらに B3 のスコアを市場に混ぜたとき(w を変えたとき)の成績も見る。
評価方法は実験1・2と同じ(時間順5ブロック、未来を予測)。

使い方(リポジトリのルートで実行):
    python scripts\\experiment_v3.py
"""
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from experiment_blend import zscore_in_race  # noqa: E402
from experiment_market_free import (  # noqa: E402
    DB_PATH,
    FEATURE_COLS,
    MARKET_COLS,
    N_BLOCKS,
    eval_race,
    fit_predict,
    pct,
    sign_test_p,
)
from features_v3 import FEATURE_COLS_V3, NEW_COLS, build_features_v3  # noqa: E402

BLEND_WEIGHTS = [0.1, 0.25, 0.5, 1.0]


def load_features_v3() -> pd.DataFrame:
    conn = sqlite3.connect(DB_PATH)
    races = pd.read_sql_query("SELECT * FROM races", conn)
    results = pd.read_sql_query("SELECT * FROM results", conn)
    conn.close()

    jra = races["race_id"].str[4:6].isin([f"{i:02d}" for i in range(1, 11)])
    races = races[jra]
    results = results[results["race_id"].isin(races["race_id"])]

    df = build_features_v3(races, results)
    df = df[df["odds"].notna()].copy()
    return df.sort_values(["race_date_dt", "race_id"]).reset_index(drop=True)


def summarize_rows(rows: list[dict]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def line(name: str, d: pd.DataFrame) -> str:
    pad = 30 - sum(2 if ord(ch) > 255 else 1 for ch in name)
    return (
        f"{name}{' ' * max(pad, 1)}"
        f"{pct(d['model_win'].mean()):>9}{pct(d['model_place'].mean()):>10}"
        f"{d['model_overlap'].mean():>10.2f}{pct((d['model_overlap'] == 3).mean()):>10}"
    )


def main() -> None:
    print("特徴量を作成中(v3)...")
    df = load_features_v3()
    print(f"対象: {df['race_id'].nunique()}レース / {len(df)}頭")
    print("新特徴量の欠損率:")
    for c in NEW_COLS:
        print(f"  {c:<24}{df[c].isna().mean() * 100:5.1f}%")

    race_order = df["race_id"].drop_duplicates().tolist()
    block_of = {}
    for b, ids in enumerate(np.array_split(race_order, N_BLOCKS)):
        for rid in ids:
            block_of[rid] = b
    df["block"] = df["race_id"].map(block_of)

    cols_b = [c for c in FEATURE_COLS if c not in MARKET_COLS]
    cols_b3 = [c for c in FEATURE_COLS_V3 if c not in MARKET_COLS]
    cols_a3 = list(FEATURE_COLS_V3)

    rows = {"B": [], "B3": [], "A3": []}
    blend_rows = {w: [] for w in BLEND_WEIGHTS}
    importance_b3 = []

    for test_block in range(1, N_BLOCKS):
        train = df[df["block"] < test_block]
        test = df[df["block"] == test_block].copy()
        print(f"  ブロック{test_block}: 学習 {train['race_id'].nunique()}レース → 予測 {test['race_id'].nunique()}レース")

        _, s_b = fit_predict(train, test, cols_b, monotone=False)
        m_b3, s_b3 = fit_predict(train, test, cols_b3, monotone=False)
        _, s_a3 = fit_predict(train, test, cols_a3, monotone=True)

        for key, score in (("B", s_b), ("B3", s_b3), ("A3", s_a3)):
            t = test.assign(score=score)
            for _, g in t.groupby("race_id"):
                r = eval_race(g)
                if r is not None:
                    rows[key].append(r)

        test["z_market"] = zscore_in_race(-np.log(test["odds"].astype(float)), test["race_id"])
        test["z_b3"] = zscore_in_race(pd.Series(s_b3, index=test.index), test["race_id"])
        for w in BLEND_WEIGHTS:
            t = test.assign(score=test["z_market"] + w * test["z_b3"])
            for _, g in t.groupby("race_id"):
                r = eval_race(g)
                if r is not None:
                    blend_rows[w].append(r)

        if test_block == N_BLOCKS - 1:
            gain = m_b3.feature_importance("gain")
            importance_b3 = sorted(zip(cols_b3, gain / gain.sum()), key=lambda x: -x[1])[:12]

    base = summarize_rows(rows["B"])
    print("\n=== 結果(未来を予測した全レース) ===")
    print(f"評価レース数: {len(base)}")
    print(f"{'':<30}{'◎単勝率':>9}{'◎複勝率':>10}{'上位3頭一致':>10}{'三連複率':>10}")
    fav = pd.DataFrame(
        {
            "model_win": base["fav_win"],
            "model_place": base["fav_place"],
            "model_overlap": base["fav_overlap"],
        }
    )
    print(line("1番人気(基準)", fav))
    print(line("B  市場なし(現行の特徴量)", summarize_rows(rows["B"])))
    print(line("B3 市場なし(+新特徴量)", summarize_rows(rows["B3"])))
    print(line("A3 全特徴量(+新特徴量)", summarize_rows(rows["A3"])))

    print("\n=== 1番人気との比較(符号検定) ===")
    for key, label in (("B", "B "), ("B3", "B3"), ("A3", "A3")):
        d = summarize_rows(rows[key])
        out = [f"{label} ◎と1番人気が同じ馬: {pct(d['same_top1'].mean())}"]
        for k, jp in (("win", "単勝"), ("place", "複勝")):
            m, f = d[f"model_{k}"], d[f"fav_{k}"]
            b, c = int((m & ~f).sum()), int((~m & f).sum())
            out.append(f"{jp}: モデルだけ{b}/人気だけ{c} p={sign_test_p(b, c):.3f}")
        print("  " + " | ".join(out))

    print("\n=== 市場 + B3 の足し算(w=0 は1番人気順) ===")
    print(f"{'w':>5}{'◎単勝率':>10}{'◎複勝率':>10}{'上位3頭一致':>12}{'三連複率':>10}  単勝/複勝(モデルのみ/人気のみ p)")
    for w in BLEND_WEIGHTS:
        d = summarize_rows(blend_rows[w])
        parts = []
        for k in ("win", "place"):
            m, f = d[f"model_{k}"], d[f"fav_{k}"]
            b, c = int((m & ~f).sum()), int((~m & f).sum())
            parts.append(f"{b}/{c} p={sign_test_p(b, c):.2f}")
        print(
            f"{w:>5}{pct(d['model_win'].mean()):>11}{pct(d['model_place'].mean()):>10}"
            f"{d['model_overlap'].mean():>12.2f}{pct((d['model_overlap'] == 3).mean()):>10}"
            f"  {parts[0]} / {parts[1]}"
        )

    print("\n=== B3 の特徴量の重要度(最後のブロック、上位12) ===")
    for col, v in importance_b3:
        mark = " *新" if col in NEW_COLS else ""
        print(f"  {col:<24}{v * 100:5.1f}%{mark}")


if __name__ == "__main__":
    main()
