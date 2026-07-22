# 🛍️ Discord Shop Bot

Discord上で商品を販売・PayPay決済自動検証・チケット管理するBotシステム。

## 機能概要

| 機能 | 説明 |
|------|------|
| 商品管理 | 商品の登録・画像添付・陳列・無効化 |
| チケットシステム | 購入者ごとにプライベートチャンネルを自動生成 |
| PayPay自動検証 | 送金完了URLから**実際の金額を正規表現＋HTMLスクレイピング＋APIで抽出・検証** |
| 権限制御 | 購入者＋オーナー＋管理者のみがチケットにアクセス可能 |

## 🔐 支払い検証の仕組み

購入者が `/pay_confirm` で送信したPayPal送金完了URLに対し、**3段階の戦略**で実際の金額を抽出します：

```
戦略1: URL正規表現
  └─ URLパスやクエリパラメータから ¥X,XXX 形式の金額を直接抽出
     ├─ 成功＆金額OK → ✅ 自動承認
     └─ 失敗 → 戦略2へ

戦略2: HTMLスクレイピング
  └─ ページを取得し、JSON-LD / data-amount属性 / HTMLテキストから金額を抽出
     ├─ 成功＆金額OK → ✅ 自動承認
     └─ 失敗 → 戦略3へ

戦略3: PayPay公式API
  └─ Payment IDを抽出し、PayPay APIで公式照合
     ├─ 成功＆金額OK → ✅ 自動承認
     └─ 失敗 → 🔴 オーナーに手動確認を依頼
```

**自己申告は一切信用しません。** 提出されたURLからシステムが実際の金額を抽出し、登録金額と比較します。

## フロー

```
1. オーナーが商品登録 → 陳列チャンネルに投稿
2. 購入者が「購入する」→ チケットチャンネル自動生成（プライベート）
3. チケット内でPayPayリンク表示 → 購入者が支払い
4. 購入者が送金完了URLを送信 → システムが自動検証
5. 金額OK → 自動承認 → オーナーにエフェメラル通知 → 発送へ
   金額NG → オーナーに手動確認依頼
```

## セットアップ

### 1. 必要条件

- Python 3.10+
- Discord Bot Token ([Discord Developer Portal](https://discord.com/developers/applications))
- PayPay API認証情報（オプション：自動リンク生成用）

### 2. インストール

```bash
cd discord-shop-bot
pip install -r requirements.txt
cp .env.example .env
# .env を編集して設定を記入
```

### 3. Discord Bot の招待

Botに必要な権限:
- Manage Channels
- Manage Roles
- Send Messages
- Read Message History
- Attach Files
- Use Slash Commands

### 4. 起動

```bash
python main.py
```

## コマンド一覧

### 商品管理（管理者のみ）

| コマンド | 説明 |
|----------|------|
| `/product_add` | 商品を登録（モーダル入力） |
| `/product_image <product_id> <image>` | 商品に画像を添付 |
| `/product_display <product_id>` | 商品を陳列チャンネルに投稿 |
| `/product_list` | 登録商品の一覧表示 |
| `/product_remove <product_id>` | 商品を無効化 |

### チケット管理

| コマンド | 説明 |
|----------|------|
| `/ticket_create <product_id>` | 購入チケットを作成 |
| `/ticket_list` | アクティブなチケット一覧（管理者） |

### 支払い管理

| コマンド | 説明 |
|----------|------|
| `/paypay_set_link <ticket_id> <link>` | PayPayリンクを設定（管理者） |
| `/paypay_generate <ticket_id>` | PayPay APIでリンク自動生成（管理者） |
| `/pay_confirm <ticket_id> <url>` | 支払い完了URLを提出（購入者）→ **自動検証実行** |
| `/pay_verify <ticket_id>` | 手動検証・承認（管理者） |
| `/pay_force_approve <ticket_id>` | 検証をバイパスして強制承認（管理者） |
| `/pay_check <ticket_id>` | PayPay APIでステータス確認（管理者） |

## 環境変数

| 変数 | 説明 | 必須 |
|------|------|------|
| `DISCORD_TOKEN` | Botトークン | ✅ |
| `PRODUCT_DISPLAY_CHANNEL_ID` | 商品陳列チャンネルID | ✅ |
| `TICKET_CREATION_CHANNEL_ID` | チケット作成チャンネルID | — |
| `TICKET_CATEGORY_ID` | チケット用カテゴリID | ✅ |
| `OWNER_USER_ID` | オーナーのDiscordユーザーID | ✅ |
| `ADMIN_ROLE_ID` | 管理者ロールID | — |
| `PAYPAY_API_KEY` | PayPay APIキー | — |
| `PAYPAY_API_SECRET` | PayPay APIシークレット | — |
| `PAYPAY_MERCHANT_ID` | PayPayマーチャントID | — |
| `PAYPAY_IS_PRODUCTION` | 本番環境フラグ | — |

## ディレクトリ構成

```
discord-shop-bot/
├── main.py              # Botエントリポイント
├── config.py            # 設定管理
├── database.py          # SQLiteデータベース
├── paypay_verifier.py   # 🔐 PayPay金額抽出・検証エンジン
├── cogs/
│   ├── __init__.py
│   ├── products.py      # 商品管理 Cog
│   ├── tickets.py       # チケット管理 Cog
│   └── paypay.py        # PayPay決済 Cog
├── requirements.txt
├── .env.example
└── README.md
```
