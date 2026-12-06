"""実験: オッズ・人気を外した(市場なし)モデルは、1番人気に勝てるか?

  A  現行: 全特徴量(オッズ・人気には単調制約)
  B  市場なし: オッズ・人気を特徴量から外す
  基準: 1番人気(オッズ最小の馬)

評価: レースを時間順に5ブロックに分け、
      「ブロック1..i で学習 → ブロックi+1 を予測」を4回繰り返す(未来を予測する形)。
      予測できた全レースで、◎単勝率・◎複勝率・上位3頭一致数・三連複率を比べる。

使い方(リポジトリのルートで実行):
    python scripts\\experiment_market_free.py

注意:
  - DBのオッズ・人気は「確定後」の値。本番の予測時点(金・土)のオッズとは少し違う
  - ハイパーパラメータは本番(model.txt)と同一ではない。A と B の相対比較が目的
"""
import math
import sqlite3
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from features import FEATURE_COLS, build_features  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = REPO_ROOT / "data" / "keiba.db"

MARKET_COLS = ["popularity", "odds"]
N_BLOCKS = 5
NUM_ROUNDS = 100
PARAMS = dict(
    objective="lambdarank",
    learning_rate=0.05,
    num_leaves=15,
    min_data_in_leaf=20,
    feature_fraction=0.9,
    verbose=-1,
    seed=42,
)


# ------------------------------------------------------------ データ
def load_features() -> pd.DataFrame:
    conn = sqlite3.connect(DB_PATH)
    races = pd.read_sql_query("SELECT * FROM races", conn)
    results = pd.read_sql_query("SELECT * FROM results", conn)
    conn.close()

    jra = races["race_id"].str[4:6].isin([f"{i:02d}" for i in range(1, 11)])
    races = races[jra]
    results = results[results["race_id"].isin(races["race_id"])]

    df = build_features(races, results)
    # 本番と同じく、オッズなしの馬は対象外
    df = df[df["odds"].notna()].copy()
    return df.sort_values(["race_date_dt", "race_id"]).reset_index(drop=True)


# ------------------------------------------------------------ 学習・予測
def fit_predict(train: pd.DataFrame, test: pd.DataFrame, cols: list[str], monotone: bool):
    group = train.groupby("race_id", sort=False).size().values
    dtrain = lgb.Dataset(train[cols], label=train["relevance"], group=group)
    params = dict(PARAMS)
    if monotone:
        params["monotone_constraints"] = [-1 if c in MARKET_COLS else 0 for c in cols]
    model = lgb.train(params, dtrain, num_boost_round=NUM_ROUNDS)
    return model, model.predict(test[cols])


# ------------------------------------------------------------ 1レースの評価
def eval_race(g: pd.DataFrame) -> dict | None:
    if g["finish_position_num"].notna().sum() < 3 or len(g) < 5:
        return None
    by_model = g.sort_values("score", ascending=False)
    by_fav = g.sort_values(["odds", "popularity"], kind="stable")
    m1, f1 = by_model.iloc[0], by_fav.iloc[0]
    if pd.isna(m1["finish_position_num"]) or pd.isna(f1["finish_position_num"]):
        return None
    m3, f3 = by_model.head(3), by_fav.head(3)
    return {
        "n_runners": len(g),
        "model_win": bool(m1["finish_position_num"] == 1),
        "model_place": bool(m1["finish_position_num"] <= 3),
        "model_overlap": int((m3["finish_position_num"] <= 3).sum()),
        "fav_win": bool(f1["finish_position_num"] == 1),
        "fav_place": bool(f1["finish_position_num"] <= 3),
        "fav_overlap": int((f3["finish_position_num"] <= 3).sum()),
        "same_top1": bool(m1["horse_name"] == f1["horse_name"]),
    }


def sign_test_p(b: int, c: int) -> float:
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n)


def pct(x: float) -> str:
    return f"{x * 100:5.1f}%"


# ------------------------------------------------------------ main
def main() -> None:
    print("特徴量を作成中...")
    df = load_features()
    n_races = df["race_id"].nunique()
    print(f"対象: {n_races}レース / {len(df)}頭  ({df['race_date_dt'].min():%Y-%m-%d} 〜 {df['race_date_dt'].max():%Y-%m-%d})")

    # レースを時間順にブロックへ
    race_order = df["race_id"].drop_duplicates().tolist()
    block_of = {}
    for b, ids in enumerate(np.array_split(race_order, N_BLOCKS)):
        for rid in ids:
            block_of[rid] = b
    df["block"] = df["race_id"].map(block_of)

    variants = {
        "A 現行(全特徴量)": ([c for c in FEATURE_COLS], True),
        "B 市場なし(オッズ・人気を外す)": ([c for c in FEATURE_COLS if c not in MARKET_COLS], False),
    }

    all_rows = {name: [] for name in variants}
    importance = {}

    for test_block in range(1, N_BLOCKS):
        train = df[df["block"] < test_block]
        test = df[df["block"] == test_block].copy()
        print(f"  ブロック{test_block}: 学習 {train['race_id'].nunique()}レース → 予測 {test['race_id'].nunique()}レース")
        for name, (cols, mono) in variants.items():
            model, score = fit_predict(train, test, cols, mono)
            t = test.assign(score=score)
            for _, g in t.groupby("race_id"):
                r = eval_race(g)
                if r is not None:
                    all_rows[name].append(r)
            if test_block == N_BLOCKS - 1:
                gain = model.feature_importance("gain")
                importance[name] = sorted(
                    zip(cols, gain / gain.sum()), key=lambda x: -x[1]
                )[:8]

    # ---- 結果
    print("\n=== 結果(未来を予測した全レース) ===")
    any_name = next(iter(all_rows))
    base = pd.DataFrame(all_rows[any_name])
    print(f"評価レース数: {len(base)}")
    print(f"{'':<28}{'◎単勝率':>9}{'◎複勝率':>9}{'上位3頭一致':>11}{'三連複率':>9}")
    print(
        f"{'1番人気(基準)':<24}{pct(base['fav_win'].mean()):>10}{pct(base['fav_place'].mean()):>10}"
        f"{base['fav_overlap'].mean():>11.2f}{pct((base['fav_overlap'] == 3).mean()):>10}"
    )
    rand_win = (1 / base["n_runners"]).mean()
    rand_place = (np.minimum(3, base["n_runners"]) / base["n_runners"]).mean()
    print(f"{'ランダム':<24}{pct(rand_win):>10}{pct(rand_place):>10}")

    for name, rows in all_rows.items():
        d = pd.DataFrame(rows)
        print(
            f"{name:<{28 - sum(1 for ch in name if ord(ch) > 255)}}"
            f"{pct(d['model_win'].mean()):>10}{pct(d['model_place'].mean()):>10}"
            f"{d['model_overlap'].mean():>11.2f}{pct((d['model_overlap'] == 3).mean()):>10}"
        )

    print("\n=== 1番人気との比較(符号検定) ===")
    for name, rows in all_rows.items():
        d = pd.DataFrame(rows)
        out = [f"{name}  ◎と1番人気が同じ馬: {pct(d['same_top1'].mean())}"]
        for key, label in (("win", "単勝"), ("place", "複勝")):
            m, f = d[f"model_{key}"], d[f"fav_{key}"]
            b, c = int((m & ~f).sum()), int((~m & f).sum())
            out.append(f"{label}: モデルだけ{b}/人気だけ{c} p={sign_test_p(b, c):.3f}")
        print("  " + " | ".join(out))

    print("\n=== 特徴量の重要度(最後のブロックのモデル、上位8) ===")
    for name, items in importance.items():
        print(f"[{name}]")
        for col, v in items:
            print(f"  {col:<24}{v * 100:5.1f}%")


if __name__ == "__main__":
    main()
