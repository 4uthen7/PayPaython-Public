"""
PayPay 支払いリンク検証エンジン

購入者が送ってきたPayPayリンクから実際の送金額を抽出し、
チケットに登録された金額と一致するか自動検証する。

戦略（優先度順）:
  1. URL内に金額が埋め込まれているか正規表現で抽出
  2. HTMLページを取得し、金額表示を正規表現でスクレイピング
  3. PayPay APIで公式に照合（APIキー設定済みの場合）
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import Optional
from urllib.parse import urlparse, parse_qs

import aiohttp

import config

log = logging.getLogger("shop-bot.verifier")

# ──────────────────────────────────────────────
# 金額抽出の正規表現パターン集
# ──────────────────────────────────────────────

# 日本円表記: ¥1,234 / ¥1234 / 1,234円 / 1234円 / ¥ 1,234 など
_RE_YEN_AMOUNT = re.compile(
    r'(?:¥|￥|\\|yen\s*)?\s*([\d,]+)\s*(?:円|yen|JPY)?',
    re.IGNORECASE
)

# 金額のみ（カンマ区切り）: 1,234
_RE_NUMBER_WITH_COMMAS = re.compile(r'\b([\d,]{2,})\b')

# 金額 + 円が逆順: 円1,234
_RE_YEN_POSTFIX = re.compile(r'(?:円|yen|JPY)\s*([\d,]+)', re.IGNORECASE)

# HTML内の金額要素を探す: <span>¥1,234</span> / data-amount="1234" など
_RE_HTML_AMOUNT = re.compile(
    r'''(?:amount|price|total|value|data-amount)[=:]['"]?\s*([\d,]+)''',
    re.IGNORECASE
)

# HTML内の数値（汎用）
_RE_HTML_NUMERIC = re.compile(r'>\s*[¥￥]?\s*([\d,]{2,})\s*(?:円|yen)?\s*<')

# JSON-LD 構造化データ内の price
_RE_JSONLD_PRICE = re.compile(r'"price"\s*:\s*"?([\d,]+)"?')

# ──────────────────────────────────────────────
# PayPay 固有 URL パターン
# ──────────────────────────────────────────────

PAYPAY_DOMAINS = {
    "paypay.ne.jp",
    "www.paypay.ne.jp",
    "payment.paypay.ne.jp",
    "stg-paypay.ne.jp" if not config.PAYPAY_IS_PRODUCTION else None,
}

# PayPay URL パスの正規表現
_RE_PAYPAY_NOTICE = re.compile(r'/notice/([a-zA-Z0-9_-]+)')
_RE_PAYPAY_PAYMENT = re.compile(r'/payment/([a-zA-Z0-9_-]+)')
_RE_PAYPAY_RECEIPT = re.compile(r'/receipt[/?]')
_RE_PAYPAY_RESULT = re.compile(r'/(result|complete|success|done)[/?]')


@dataclass
class VerificationResult:
    """検証結果"""
    success: bool
    extracted_amount: Optional[int] = None
    expected_amount: Optional[int] = None
    method: str = "unknown"        # "url_regex" | "html_scrape" | "api" | "none"
    detail: str = ""


class PayPayVerifier:
    """PayPay 支払い検証エンジン"""

    def __init__(self) -> None:
        self.session: Optional[aiohttp.ClientSession] = None

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=15),
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
                        "AppleWebKit/605.1.15 (KHTML, like Gecko) "
                        "Version/17.0 Mobile/15E148 Safari/604.1"
                    ),
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "ja-JP,ja;q=0.9,en;q=0.8",
                }
            )
        return self.session

    async def close(self) -> None:
        if self.session and not self.session.closed:
            await self.session.close()

    # ── 戦略1: URLから直接抽出 ──────────────────

    def _extract_from_url(self, url: str) -> Optional[int]:
        """URL文字列から直接金額を抽出する"""
        parsed = urlparse(url)

        # クエリパラメータから探す
        params = parse_qs(parsed.query)
        for key in ("amount", "price", "total", "sum", "value", "val"):
            if key in params:
                try:
                    raw = params[key][0].replace(",", "")
                    return int(raw)
                except ValueError:
                    continue

        # URLパスからパターンマッチ
        for pattern in [_RE_YEN_AMOUNT, _RE_NUMBER_WITH_COMMAS]:
            match = pattern.search(parsed.path)
            if match:
                try:
                    return int(match.group(1).replace(",", ""))
                except ValueError:
                    continue

        # URL全体から
        for pattern in [_RE_YEN_AMOUNT, _RE_YEN_POSTFIX]:
            match = pattern.search(url)
            if match:
                try:
                    return int(match.group(1).replace(",", ""))
                except ValueError:
                    continue

        return None

    # ── 戦略2: HTMLページを取得してスクレイピング ──

    async def _scrape_page(self, url: str) -> Optional[int]:
        """PayPayのページを取得し、HTMLから金額を抽出する"""
        try:
            session = await self._ensure_session()
            async with session.get(url, allow_redirects=True) as resp:
                if resp.status != 200:
                    log.debug(f"Scrape: HTTP {resp.status} for {url}")
                    return None

                html = await resp.text()
                if not html:
                    return None

                return self._extract_from_html(html)

        except aiohttp.ClientError as e:
            log.debug(f"Scrape: connection error for {url}: {e}")
            return None
        except Exception as e:
            log.debug(f"Scrape: unexpected error for {url}: {e}")
            return None

    def _extract_from_html(self, html: str) -> Optional[int]:
        """HTML文字列から金額を抽出する（複数パターン試行）"""
        candidates: list[int] = []

        # JSON-LD (schema.org/Product, schema.org/Invoice など)
        for match in _RE_JSONLD_PRICE.finditer(html):
            try:
                candidates.append(int(match.group(1).replace(",", "")))
            except ValueError:
                pass

        # data-amount 属性など
        for match in _RE_HTML_AMOUNT.finditer(html):
            try:
                candidates.append(int(match.group(1).replace(",", "")))
            except ValueError:
                pass

        # HTML内の金額表示
        for match in _RE_HTML_NUMERIC.finditer(html):
            try:
                candidates.append(int(match.group(1).replace(",", "")))
            except ValueError:
                pass

        # テキスト全体から円表記
        # タグを除去したプレーンテキスト
        text = re.sub(r'<[^>]+>', ' ', html)
        for pattern in [_RE_YEN_AMOUNT, _RE_YEN_POSTFIX]:
            for match in pattern.finditer(text):
                try:
                    candidates.append(int(match.group(1).replace(",", "")))
                except ValueError:
                    pass

        if not candidates:
            return None

        # 最も頻出する金額、または最も大きい金額を返す
        # （通常、ページ内で最も目立つ金額が送金額）
        from collections import Counter
        counter = Counter(candidates)
        most_common = counter.most_common(1)
        if most_common:
            return most_common[0][0]

        return None

    # ── 戦略3: PayPay API で公式照合 ──

    async def _verify_via_api(self, payment_id: str) -> Optional[int]:
        """PayPay API で支払い金額を公式確認"""
        if not config.PAYPAY_API_KEY:
            return None

        token = await self._get_api_token()
        if not token:
            return None

        path = f"/v2/payments/{payment_id}"
        sig, nonce, ts = self._generate_hmac("GET", path)

        headers = {
            "Authorization": f"Bearer {token}",
            "X-CONSUMER-KEY": config.PAYPAY_API_KEY,
            "X-SIGNATURE": sig,
            "X-TIMESTAMP": ts,
            "X-NONCE": nonce,
        }

        try:
            session = await self._ensure_session()
            async with session.get(
                f"{config.PAYPAY_API_BASE}{path}",
                headers=headers,
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    body = data.get("data", data)
                    if body.get("status") == "COMPLETED":
                        return body.get("amount", {}).get("amount")
                else:
                    log.debug(f"API: HTTP {resp.status}")
        except Exception as e:
            log.debug(f"API: error {e}")

        return None

    async def _get_api_token(self) -> Optional[str]:
        """PayPay API アクセストークン（キャッシュ付き）"""
        if not hasattr(self, "_token"):
            self._token: Optional[str] = None
            self._token_expiry: float = 0.0

        if self._token and time.time() < self._token_expiry:
            return self._token

        path = "/v2/code"
        sig, nonce, ts = self._generate_hmac("POST", path, "")

        headers = {
            "X-CONSUMER-KEY": config.PAYPAY_API_KEY or "",
            "X-SIGNATURE": sig,
            "X-TIMESTAMP": ts,
            "X-NONCE": nonce,
            "Content-Type": "application/json",
        }

        body = {
            "clientId": config.PAYPAY_API_KEY,
            "clientSecret": config.PAYPAY_API_SECRET,
            "merchantId": config.PAYPAY_MERCHANT_ID,
            "redirectUrl": "",
            "redirectType": "WEB_LINK",
            "scopes": ["direct_debit", "continuous_payments"],
        }

        try:
            session = await self._ensure_session()
            async with session.post(
                f"{config.PAYPAY_API_BASE}{path}",
                headers=headers,
                json=body,
            ) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    self._token = data.get("access_token")
                    self._token_expiry = time.time() + data.get("expires_in", 3600) - 60
                    return self._token
        except Exception as e:
            log.debug(f"API token: {e}")

        return None

    @staticmethod
    def _generate_hmac(method: str, path: str, body: str = "",
                       content_type: str = "application/json") -> tuple[str, str, str]:
        timestamp = str(int(time.time()))
        nonce = uuid.uuid4().hex[:16]
        payload = f"{method}\n{path}\n{content_type}\n{nonce}\n{timestamp}\n{body}"
        signature = hmac.new(
            (config.PAYPAY_API_SECRET or "").encode(),
            payload.encode(),
            hashlib.sha256
        ).hexdigest()
        return signature, nonce, timestamp

    # ── メイン検証 ──

    async def verify(self, url: str, expected_amount: int) -> VerificationResult:
        """
        PayPayリンクから金額を抽出し、期待金額と一致するか検証する。

        戦略:
          1. URLから直接抽出
          2. HTMLスクレイピング
          3. PayPay API（IDがURLから取れる場合）

        Returns:
            VerificationResult
        """
        # 1. URL直接抽出
        url_amount = self._extract_from_url(url)
        if url_amount is not None:
            if url_amount >= expected_amount:
                return VerificationResult(
                    success=True,
                    extracted_amount=url_amount,
                    expected_amount=expected_amount,
                    method="url_regex",
                    detail=f"URLから金額 ¥{url_amount:,} を検出しました"
                )
            else:
                return VerificationResult(
                    success=False,
                    extracted_amount=url_amount,
                    expected_amount=expected_amount,
                    method="url_regex",
                    detail=f"URLから検出した金額 ¥{url_amount:,} が期待金額 ¥{expected_amount:,} を下回っています"
                )

        # 2. HTMLスクレイピング
        html_amount = await self._scrape_page(url)
        if html_amount is not None:
            if html_amount >= expected_amount:
                return VerificationResult(
                    success=True,
                    extracted_amount=html_amount,
                    expected_amount=expected_amount,
                    method="html_scrape",
                    detail=f"ページから金額 ¥{html_amount:,} を検出しました"
                )
            else:
                return VerificationResult(
                    success=False,
                    extracted_amount=html_amount,
                    expected_amount=expected_amount,
                    method="html_scrape",
                    detail=f"ページから検出した金額 ¥{html_amount:,} が期待金額 ¥{expected_amount:,} を下回っています"
                )

        # 3. PayPay API
        parsed = urlparse(url)
        payment_id_match = _RE_PAYPAY_NOTICE.search(parsed.path) or _RE_PAYPAY_PAYMENT.search(parsed.path)
        if payment_id_match:
            pid = payment_id_match.group(1)
            api_amount = await self._verify_via_api(pid)
            if api_amount is not None:
                if api_amount >= expected_amount:
                    return VerificationResult(
                        success=True,
                        extracted_amount=api_amount,
                        expected_amount=expected_amount,
                        method="api",
                        detail=f"PayPay APIで金額 ¥{api_amount:,} を確認しました"
                    )
                else:
                    return VerificationResult(
                        success=False,
                        extracted_amount=api_amount,
                        expected_amount=expected_amount,
                        method="api",
                        detail=f"PayPay APIの金額 ¥{api_amount:,} が期待金額 ¥{expected_amount:,} を下回っています"
                    )

        # 全戦略失敗
        return VerificationResult(
            success=False,
            expected_amount=expected_amount,
            method="none",
            detail="リンクから金額を抽出できませんでした。URLが正しいか確認してください。"
        )

    def is_paypay_url(self, url: str) -> bool:
        """PayPayのURLかどうか判定"""
        try:
            domain = urlparse(url).netloc.lower()
            return any(d in domain for d in PAYPAY_DOMAINS if d)
        except Exception:
            return False


# グローバルインスタンス
verifier = PayPayVerifier()
