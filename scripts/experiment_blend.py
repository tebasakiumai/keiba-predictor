"""実験2: 市場(オッズ)に、市場なしモデル(B)のスコアを混ぜると成績は上がるか?

  スコア = z(-ln オッズ) + w * z(Bモデルのスコア)    ※ z はレース内で標準化
  w=0 は「1番人気順」そのもの。w を増やすと、Bの意見を足していく。

評価方法は experiment_market_free.py と同じ(時間順5ブロック、未来を予測)。

使い方(リポジトリのルートで実行):
    python scripts\\experiment_blend.py

注意: w を複数試して良いものを選ぶと、評価データに合わせすぎる(過学習)恐れがある。
      全体として「w を増やすと一貫して良くなるか」を見ること。
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from experiment_market_free import (  # noqa: E402
    FEATURE_COLS,
    MARKET_COLS,
    N_BLOCKS,
    eval_race,
    fit_predict,
    load_features,
    pct,
    sign_test_p,
)

WEIGHTS = [0.0, 0.1, 0.25, 0.5, 1.0, 2.0]


def zscore_in_race(s: pd.Series, race_id: pd.Series) -> pd.Series:
    g = s.groupby(race_id)
    return (s - g.transform("mean")) / (g.transform("std").fillna(0) + 1e-9)


def main() -> None:
    print("特徴量を作成中...")
    df = load_features()

    race_order = df["race_id"].drop_duplicates().tolist()
    block_of = {}
    for b, ids in enumerate(np.array_split(race_order, N_BLOCKS)):
        for rid in ids:
            block_of[rid] = b
    df["block"] = df["race_id"].map(block_of)

    cols_b = [c for c in FEATURE_COLS if c not in MARKET_COLS]
    rows = {w: [] for w in WEIGHTS}

    for test_block in range(1, N_BLOCKS):
        train = df[df["block"] < test_block]
        test = df[df["block"] == test_block].copy()
        print(f"  ブロック{test_block}: 学習 {train['race_id'].nunique()}レース → 予測 {test['race_id'].nunique()}レース")

        _, score_b = fit_predict(train, test, cols_b, monotone=False)
        test["z_market"] = zscore_in_race(-np.log(test["odds"].astype(float)), test["race_id"])
        test["z_b"] = zscore_in_race(pd.Series(score_b, index=test.index), test["race_id"])

        for w in WEIGHTS:
            t = test.assign(score=test["z_market"] + w * test["z_b"])
            for _, g in t.groupby("race_id"):
                r = eval_race(g)
                if r is not None:
                    rows[w].append(r)

    print("\n=== 結果(未来を予測した全レース) ===")
    base = pd.DataFrame(rows[0.0])
    print(f"評価レース数: {len(base)}")
    print(f"{'w':>5}{'◎単勝率':>10}{'◎複勝率':>10}{'上位3頭一致':>12}{'三連複率':>10}  {'単勝(モデルのみ/人気のみ p)':<30}{'複勝(モデルのみ/人気のみ p)'}")
    for w in WEIGHTS:
        d = pd.DataFrame(rows[w])
        parts = []
        for key in ("win", "place"):
            m, f = d[f"model_{key}"], d[f"fav_{key}"]
            b, c = int((m & ~f).sum()), int((~m & f).sum())
            parts.append(f"{b:>4}/{c:<4} p={sign_test_p(b, c):.2f}")
        print(
            f"{w:>5}{pct(d['model_win'].mean()):>11}{pct(d['model_place'].mean()):>10}"
            f"{d['model_overlap'].mean():>12.2f}{pct((d['model_overlap'] == 3).mean()):>10}"
            f"  {parts[0]:<30}{parts[1]}"
        )
    print("\n※ w=0 は1番人気順と同じ。p は「1番人気順」との差の符号検定。")


if __name__ == "__main__":
    main()
