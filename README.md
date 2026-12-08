# keirin-odds-collector

競輪の**決勝レース**（S級・A級、ガールズ除く、グレードは F1/F2/G3/G2/G1/GP の全て）を対象に、
楽天競輪（Kドリームス）からオッズを取得するコード一式。

2つの収集を持つ：

1. **過去分の一括取得（backfill）** — 過去の決勝の3連単**確定オッズ全グリッド**を大量に取得し、
   「オッズだけのデータセット」に整形する。
2. **締切前オッズ収集（preclose）** — 当日の決勝について、発走前の決まった窓
   （朝の基準値＋発走60/30/10/5分前）でオッズを取得時刻つきで保存する。
   締切前オッズは後から遡れないので、運用を始めた日からしか貯まらない。

## レート規律（重要）

- リクエスト間隔は **1.0秒**。並列取得はしない。
- **429 を受けたら全体を停止**する（終了コード2）。再実行すればログ／state から自動で再開する。
- 取得は冪等。再開可能であることが前提の設計になっている。

## 構成

```
config.json                    収集範囲・窓・レートの設定
src/
  kdreams.py                   Kドリームス取得・パース共通モジュール
  build_targets.py             既存データから対象レース一覧 targets.csv を作る
  fetch_bulk.py                targets.csv を読み、確定オッズ全グリッドを一括取得
  build_store.py               生CSV → odds_store（年別csv.gz＋目録）へ整形
  collect_preclose.py          当日の締切前スナップショット収集
  pack_day.py                  スナップショットを日別tar.gz＋目録へ格納
data/
  targets.csv                  対象レース一覧（build_targets.py の出力。要コミット）
.github/workflows/
  backfill.yml                 手動実行: 過去分一括取得 → artifact にデータセットを保存
  preclose.yml                 定期実行（案）: 5分間隔で起動し締切前収集
```

## 使い方（ローカル）

```bash
pip install -r requirements.txt

# 1) 対象レース一覧を作る（データ一式のある環境で。場所は環境変数で指定できる）
python src/build_targets.py        # -> data/targets.csv

# 2) 過去分を一括取得（再開可能。--years で年を絞れる）
python src/fetch_bulk.py --targets data/targets.csv --out-dir out/backfill --years 2025,2026

# 3) オッズだけのデータセットに整形
python src/build_store.py --raw out/backfill/raw_odds.csv \
    --log out/backfill/fetch_log.json --store-dir data/odds_store

# 4) 締切前収集（当日分。当日でなければ対象特定のみ）
python src/collect_preclose.py
python src/pack_day.py 2026-12-07   # 前日分を preclose_store/ へ
```

## データセット（odds_store）のスキーマ

`build_store.py` の出力：

| ファイル | 内容 |
|---|---|
| `odds_YYYY.csv.gz` | 1行=1組合せ。列: `date, venue, race_no, class, grade, c1, c2, c3, odds` |
| `races.csv` | 1行=1レースの索引（n_riders, n_combos, status, source つき） |
| `catalog.csv` | 年別ファイルの目録（n_races, n_rows, sha256） |

- `venue` は場名（「競輪」后缀なし。例: 伊東）。
- `class` は `S` / `A`、`grade` は `F1` / `F2` / `G3` / `G1` / `G2` / `GP` に正規化済み。
- オッズは**確定オッズ**（レース終了後の最終値）。締切前に見えていた価格ではない。

読み込み例：

```python
import pandas as pd
odds = pd.read_csv("data/odds_store/odds_2025.csv.gz")
races = pd.read_csv("data/odds_store/races.csv")
```

## 締切前データ（preclose_store）のスキーマ

`pack_day.py` の出力：

| ファイル | 内容 |
|---|---|
| `YYYY-MM-DD.tar.gz` | 1スナップショット=1JSON（グリッド全体・取得時刻・算出基準入り） |
| `catalog.csv` | 全スナップショットの目録（window, fetched_at_jst, minutes_before_start, odds_basis, sha256） |

- `odds_basis`: `full_pool` / `kdreams_pool_reference` など。9:30前（モーニングは8:00前）の
  オッズはKドリームス自社プールのみの参考値であり、全体プールの値とは算出基準が違う。
- 分析では窓ラベルではなく実測の `minutes_before_start` を正とすること。

## GitHub Actions について（正直な注意）

- `backfill.yml` は手動実行（workflow_dispatch）専用。結果は artifact 保存（90日）で、
  リポジトリへの直接コミットはしない（データ量のため）。
- `preclose.yml` は**案**である。Actions の schedule は UTC・最小5分・起動遅延あり。
  5分間隔の常時実行は実行分数を大きく消費し、無料枠（プライベートrepoで月2,000分）を超える
  可能性がある。本格運用では self-hosted runner 等を検討すること。
- このリポジトリを push するには GitHub 認証が必要（現環境には無いため未push）。
  push 後は Actions タブから backfill を手動実行できる。

## 対象の定義

- 決勝のみ: race_type に「決勝」を含み「準決勝」「準々決勝」を含まないもの。
- 級班: S級とA級。ガールズ（L級）は除く。チャレンジ決勝は別区分として既定で対象外
  （`config.json` の `scope.include_challenge` で変更可）。
- グレード: F1/F2/G3/G2/G1/GP の全て。

## 輪報アーカイブ（rinpo.net）の取得

輪報は締切前オッズを5分ごとに追跡して作るAI予想紙。発行済み号が
日付別ページ（`https://rinpo.net/{YYYYMMDD}/`）に無料アーカイブされている。
アーカイブの全範囲は 2026-08-04 以降（sitemap.xml と /archive で一致を確認。
2026-12-08 時点で 123 発行日）。各号には全レース分の AI勝率・並び予想・
買い目・結果が載る（対象の定義は Kドリームス分とは別で、級班・種別を問わず
その日の全レース）。

```bash
# 発行日を日付範囲で取得（再開可能。429 で停止）
python src/fetch_rinpo_archive.py --from 2026-08-04 --to 2026-08-13 \
    --out-dir out/rinpo_archive
```

- GitHub では `.github/workflows/rinpo-backfill.yml` を手動実行する。
  推奨単位は 10 発行日/回（約700リクエスト、15〜20分）。全件（123日）は
  13 回に分ける。結果は artifact に保存される。
- sim JSON（`/sim/{date}/{rid}.json`）の `mrank` は確定オッズの人気順と
  完全一致することを第15段階で検証済み。**締切前の市場情報ではない**。
  発走前に固定されるのは AI勝率（`wp`）と紙面の内容。
- 号ページは当日中に追記される（開催追加・結果記入）。過去日の取得が前提で、
  直近分を取り直す場合は `--refresh` を使う。
