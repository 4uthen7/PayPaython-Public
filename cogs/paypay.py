"""PayPay 決済確認 Cog — 自動金額抽出・検証・承認"""

import json
import logging
import uuid
from typing import Optional

import discord
from discord.ext import commands
from discord import app_commands

import config
import database as db
from paypay_verifier import verifier, VerificationResult

log = logging.getLogger("shop-bot.paypay")


class PayPay(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    async def cog_unload(self) -> None:
        await verifier.close()

    # ── PayPayリンク設定（オーナー用） ──

    @app_commands.command(name="paypay_set_link", description="チケットにPayPayリンクを設定する")
    @app_commands.describe(ticket_id="チケットID", link="PayPay支払いリンク")
    @app_commands.default_permissions(administrator=True)
    async def paypay_set_link(
        self,
        interaction: discord.Interaction,
        ticket_id: int,
        link: str
    ) -> None:
        ticket = db.get_ticket(ticket_id)
        if not ticket:
            await interaction.response.send_message(
                f"❌ チケット `#{ticket_id}` が見つかりません。", ephemeral=True
            )
            return

        db.update_ticket_status(ticket_id, "awaiting_payment", paypay_link=link)

        if ticket["channel_id"] and interaction.guild:
            channel = interaction.guild.get_channel(ticket["channel_id"])
            if channel:
                buyer = interaction.guild.get_member(ticket["buyer_id"])
                embed = discord.Embed(
                    title="💳 PayPayリンクが設定されました",
                    description=f"以下のリンクから **¥{ticket['expected_amount']:,}** をお支払いください。",
                    color=discord.Color.green()
                )
                embed.add_field(name="支払いリンク", value=link, inline=False)
                embed.add_field(
                    name="支払い後の手順",
                    value="送金完了後、`/pay_confirm` コマンドで**送金完了画面のURL**を送信してください。\n"
                          "システムが自動で金額を確認します。",
                    inline=False
                )
                await channel.send(content=buyer.mention if buyer else "", embed=embed)

        await interaction.response.send_message(
            f"✅ チケット `#{ticket_id}` にPayPayリンクを設定しました。", ephemeral=True
        )

    # ── 支払い確認（購入者が送金後にURLを送信） ──

    @app_commands.command(name="pay_confirm", description="支払い完了を通知する（送金完了URLを添えて）")
    @app_commands.describe(ticket_id="チケットID", paypay_result_url="PayPay送金完了画面のURL")
    async def pay_confirm(
        self,
        interaction: discord.Interaction,
        ticket_id: int,
        paypay_result_url: str
    ) -> None:
        ticket = db.get_ticket(ticket_id)
        if not ticket:
            await interaction.response.send_message(
                f"❌ チケット `#{ticket_id}` が見つかりません。", ephemeral=True
            )
            return

        if interaction.user.id != ticket["buyer_id"]:
            await interaction.response.send_message(
                "❌ このチケットの購入者のみが支払い確認を実行できます。", ephemeral=True
            )
            return

        if ticket["status"] == "paid":
            await interaction.response.send_message(
                "✅ このチケットはすでに支払い済みです。", ephemeral=True
            )
            return

        # 処理中を表示
        await interaction.response.defer(ephemeral=True)

        # ─── 自動検証実行 ───
        result = await verifier.verify(paypay_result_url, ticket["expected_amount"])

        if result.success:
            # 自動承認: 金額が合致または上回っている
            db.update_ticket_status(ticket_id, "paid", paid_amount=result.extracted_amount)
            db.log_payment(
                ticket_id,
                result.extracted_amount or 0,
                paypay_result_url,
                raw_data=json.dumps({
                    "method": result.method,
                    "extracted": result.extracted_amount,
                    "url": paypay_result_url,
                })
            )

            product = db.get_product(ticket["product_id"])
            product_name = product["name"] if product else f"商品ID:{ticket['product_id']}"

            # チケットチャンネルに通知
            if ticket["channel_id"] and interaction.guild:
                channel = interaction.guild.get_channel(ticket["channel_id"])
                if channel:
                    buyer = interaction.guild.get_member(ticket["buyer_id"])
                    embed = discord.Embed(
                        title="✅ 支払い自動承認",
                        description=(
                            f"**{product_name}** の支払いが自動承認されました。\n"
                            f"{result.detail}"
                        ),
                        color=discord.Color.green()
                    )
                    embed.add_field(name="検出金額", value=f"¥{result.extracted_amount:,}", inline=True)
                    embed.add_field(name="期待金額", value=f"¥{ticket['expected_amount']:,}", inline=True)
                    embed.add_field(name="検出方法", value=result.method, inline=True)
                    embed.add_field(name="購入者", value=buyer.mention if buyer else "不明", inline=True)

                    await channel.send(embed=embed)

            # オーナーにエフェメラルで商品処理指示
            channel_mention = f"<#{ticket['channel_id']}>" if ticket['channel_id'] else "N/A"
            await interaction.followup.send(
                f"✅ **自動承認完了！**\n"
                f"{result.detail}\n\n"
                f"📦 **商品処理指示**\n"
                f"商品: **{product_name}**\n"
                f"金額: ¥{ticket['expected_amount']:,}\n"
                f"購入者: <@{ticket['buyer_id']}>\n"
                f"チケット: {channel_mention}\n\n"
                f"⚠️ 商品の発送・引き渡し準備を進めてください。",
                ephemeral=True
            )

            log.info(
                f"Auto-verified ticket #{ticket_id}: "
                f"extracted=¥{result.extracted_amount:,}, method={result.method}"
            )

        else:
            # 検証失敗: 金額不一致または抽出不可
            db.update_ticket_status(
                ticket_id,
                "payment_submitted",
                payment_ref=paypay_result_url
            )
            db.log_payment(
                ticket_id,
                result.extracted_amount or 0,
                paypay_result_url,
                raw_data=json.dumps({
                    "method": result.method,
                    "extracted": result.extracted_amount,
                    "detail": result.detail,
                    "url": paypay_result_url,
                })
            )

            # チケットチャンネルに通知
            if ticket["channel_id"] and interaction.guild:
                channel = interaction.guild.get_channel(ticket["channel_id"])
                if channel:
                    owner = interaction.guild.get_member(config.OWNER_USER_ID)
                    embed = discord.Embed(
                        title="🔴 支払い検証: 要確認",
                        description=result.detail,
                        color=discord.Color.red()
                    )
                    embed.add_field(name="期待金額", value=f"¥{ticket['expected_amount']:,}", inline=True)
                    if result.extracted_amount:
                        embed.add_field(name="検出金額", value=f"¥{result.extracted_amount:,}", inline=True)
                    embed.add_field(name="検出方法", value=result.method, inline=True)
                    embed.add_field(name="提出URL", value=paypay_result_url, inline=False)
                    if owner:
                        embed.add_field(
                            name="アクション",
                            value=f"{owner.mention} `/pay_verify {ticket_id}` で手動確認してください",
                            inline=False
                        )
                    await channel.send(embed=embed)

            await interaction.followup.send(
                f"⚠️ **自動検証に失敗しました**\n"
                f"{result.detail}\n\n"
                f"オーナーが手動で確認します。しばらくお待ちください。",
                ephemeral=True
            )

            log.warning(
                f"Verification failed for ticket #{ticket_id}: "
                f"{result.detail}"
            )

    # ── 手動検証・承認（オーナー用） ──

    @app_commands.command(name="pay_verify", description="支払いを手動検証して承認する（オーナー/管理者用）")
    @app_commands.describe(ticket_id="チケットID")
    @app_commands.default_permissions(administrator=True)
    async def pay_verify(
        self,
        interaction: discord.Interaction,
        ticket_id: int
    ) -> None:
        ticket = db.get_ticket(ticket_id)
        if not ticket:
            await interaction.response.send_message(
                f"❌ チケット `#{ticket_id}` が見つかりません。", ephemeral=True
            )
            return

        # 自動検証が失敗したチケットの場合、再度検証を試みる
        result: Optional[VerificationResult] = None
        if ticket["payment_ref"]:
            await interaction.response.defer(ephemeral=True)
            result = await verifier.verify(ticket["payment_ref"], ticket["expected_amount"])

            if result.success:
                # 再検証で成功 → 自動承認
                db.update_ticket_status(ticket_id, "paid", paid_amount=result.extracted_amount)

                product = db.get_product(ticket["product_id"])
                product_name = product["name"] if product else f"商品ID:{ticket['product_id']}"

                if ticket["channel_id"] and interaction.guild:
                    channel = interaction.guild.get_channel(ticket["channel_id"])
                    if channel:
                        embed = discord.Embed(
                            title="✅ 再検証: 支払い承認",
                            description=result.detail,
                            color=discord.Color.green()
                        )
                        embed.add_field(name="検出金額", value=f"¥{result.extracted_amount:,}")
                        embed.add_field(name="検出方法", value=result.method)
                        await channel.send(embed=embed)

                channel_mention = f"<#{ticket['channel_id']}>" if ticket['channel_id'] else "N/A"
                await interaction.followup.send(
                    f"✅ **再検証成功！** {result.detail}\n\n"
                    f"📦 商品: **{product_name}**\n"
                    f"購入者: <@{ticket['buyer_id']}>\n"
                    f"チケット: {channel_mention}\n"
                    f"⚠️ 発送準備を進めてください。",
                    ephemeral=True
                )
                return
            else:
                # 再検証も失敗 → 手動判断を促す
                await interaction.followup.send(
                    f"⚠️ 再検証でも金額を確認できませんでした。\n"
                    f"理由: {result.detail}\n\n"
                    f"**手動判断**: 購入者 <@{ticket['buyer_id']}> に直接確認するか、\n"
                    f"送金完了画面のスクリーンショットを要求してください。\n\n"
                    f"手動で承認する場合は、改めて `/pay_force_approve {ticket_id}` を実行してください。",
                    ephemeral=True
                )
                return

        # payment_ref がないケース = 従来の手動承認
        if ticket["status"] not in ("payment_submitted", "awaiting_payment"):
            await interaction.response.send_message(
                f"❌ チケット `#{ticket_id}` は承認可能な状態ではありません（現在: {ticket['status']}）。",
                ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        db.update_ticket_status(ticket_id, "paid", paid_amount=ticket["expected_amount"])

        product = db.get_product(ticket["product_id"])
        product_name = product["name"] if product else f"商品ID:{ticket['product_id']}"

        if ticket["channel_id"] and interaction.guild:
            channel = interaction.guild.get_channel(ticket["channel_id"])
            if channel:
                embed = discord.Embed(
                    title="✅ 支払い手動承認",
                    description=f"**{product_name}** の支払いが承認されました。",
                    color=discord.Color.green()
                )
                embed.add_field(name="金額", value=f"¥{ticket['expected_amount']:,}", inline=True)
                await channel.send(embed=embed)

        channel_mention = f"<#{ticket['channel_id']}>" if ticket['channel_id'] else "N/A"
        await interaction.followup.send(
            f"✅ 手動承認しました。\n\n"
            f"📦 **商品処理指示**\n"
            f"商品: **{product_name}**\n"
            f"金額: ¥{ticket['expected_amount']:,}\n"
            f"購入者: <@{ticket['buyer_id']}>\n"
            f"チケット: {channel_mention}",
            ephemeral=True
        )

    # ── 強制承認（検証バイパス） ──

    @app_commands.command(name="pay_force_approve", description="検証結果に関わらず強制的に承認する")
    @app_commands.describe(ticket_id="チケットID")
    @app_commands.default_permissions(administrator=True)
    async def pay_force_approve(
        self,
        interaction: discord.Interaction,
        ticket_id: int
    ) -> None:
        ticket = db.get_ticket(ticket_id)
        if not ticket:
            await interaction.response.send_message(
                f"❌ チケット `#{ticket_id}` が見つかりません。", ephemeral=True
            )
            return

        db.update_ticket_status(ticket_id, "paid", paid_amount=ticket["expected_amount"])

        product = db.get_product(ticket["product_id"])
        product_name = product["name"] if product else f"商品ID:{ticket['product_id']}"

        if ticket["channel_id"] and interaction.guild:
            channel = interaction.guild.get_channel(ticket["channel_id"])
            if channel:
                await channel.send(
                    embed=discord.Embed(
                        title="✅ 支払い強制承認",
                        description=f"**{product_name}** の支払いが強制承認されました。",
                        color=discord.Color.orange()
                    )
                )

        channel_mention = f"<#{ticket['channel_id']}>" if ticket['channel_id'] else "N/A"
        await interaction.response.send_message(
            f"⚠️ **強制承認** チケット `#{ticket_id}`\n"
            f"商品: **{product_name}**\n"
            f"購入者: <@{ticket['buyer_id']}>\n"
            f"チケット: {channel_mention}",
            ephemeral=True
        )

    # ── PayPayリンク自動生成（API設定済みの場合） ──

    @app_commands.command(name="paypay_generate", description="PayPay APIで支払いリンクを自動生成する")
    @app_commands.describe(ticket_id="チケットID")
    @app_commands.default_permissions(administrator=True)
    async def paypay_generate(
        self,
        interaction: discord.Interaction,
        ticket_id: int
    ) -> None:
        if not config.PAYPAY_API_KEY:
            await interaction.response.send_message(
                "❌ PayPay APIが設定されていません。`.env` に認証情報を設定してください。", ephemeral=True
            )
            return

        ticket = db.get_ticket(ticket_id)
        if not ticket:
            await interaction.response.send_message(
                f"❌ チケット `#{ticket_id}` が見つかりません。", ephemeral=True
            )
            return

        product = db.get_product(ticket["product_id"])
        product_name = product["name"] if product else "商品"

        await interaction.response.defer(ephemeral=True)

        # PayPay API で支払い作成
        from paypay_verifier import PayPayVerifier
        api = PayPayVerifier()

        order_id = f"TICKET-{ticket_id}-{uuid.uuid4().hex[:8]}"
        path = "/v2/payments"
        body = {
            "merchantPaymentId": order_id,
            "amount": {"amount": ticket["expected_amount"], "currency": "JPY"},
            "codeType": "ORDER_QR",
            "orderDescription": product_name,
            "isAuthorization": False,
            "redirectUrl": "",
            "redirectType": "WEB_LINK",
        }

        token = await api._get_api_token()
        if not token:
            await interaction.followup.send("❌ PayPay API認証に失敗しました。", ephemeral=True)
            await api.close()
            return

        import hashlib, hmac, time as _time
        timestamp = str(int(_time.time()))
        nonce = uuid.uuid4().hex[:16]
        payload = f"POST\n{path}\napplication/json\n{nonce}\n{timestamp}\n{json.dumps(body)}"
        signature = hmac.new(
            (config.PAYPAY_API_SECRET or "").encode(),
            payload.encode(),
            hashlib.sha256
        ).hexdigest()

        headers = {
            "Authorization": f"Bearer {token}",
            "X-CONSUMER-KEY": config.PAYPAY_API_KEY or "",
            "X-SIGNATURE": signature,
            "X-TIMESTAMP": timestamp,
            "X-NONCE": nonce,
            "Content-Type": "application/json",
        }

        import aiohttp as _aiohttp
        try:
            async with _aiohttp.ClientSession() as session:
                async with session.post(
                    f"{config.PAYPAY_API_BASE}{path}",
                    headers=headers,
                    json=body,
                    timeout=_aiohttp.ClientTimeout(total=15)
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        result_data = data.get("data", {})
                        pay_link = result_data.get("url", "")
                        payment_id = result_data.get("paymentId", "")

                        db.update_ticket_status(ticket_id, "awaiting_payment",
                                                paypay_link=pay_link, payment_ref=payment_id)

                        await interaction.followup.send(
                            f"✅ PayPayリンクを生成しました。\nリンク: {pay_link}\nPayment ID: `{payment_id}`",
                            ephemeral=True
                        )

                        if ticket["channel_id"] and interaction.guild:
                            channel = interaction.guild.get_channel(ticket["channel_id"])
                            if channel:
                                buyer = interaction.guild.get_member(ticket["buyer_id"])
                                embed = discord.Embed(
                                    title="💳 お支払いリンク",
                                    description=f"**¥{ticket['expected_amount']:,}** のお支払い",
                                    color=discord.Color.green()
                                )
                                embed.add_field(name="リンク", value=pay_link, inline=False)
                                embed.add_field(
                                    name="注意",
                                    value="支払い完了後、`/pay_confirm` で送金完了URLを送信してください。\n"
                                          "金額は自動検証されます。",
                                    inline=False
                                )
                                await channel.send(content=buyer.mention if buyer else "", embed=embed)
                    else:
                        text = await resp.text()
                        await interaction.followup.send(
                            f"❌ PayPay API エラー: {resp.status}", ephemeral=True
                        )
                        log.error(f"PayPay create error: {resp.status} {text}")
        except Exception as e:
            await interaction.followup.send(f"❌ 通信エラー: {e}", ephemeral=True)
        finally:
            await api.close()

    # ── ステータス確認 ──

    @app_commands.command(name="pay_check", description="PayPay APIで支払いステータスを確認する")
    @app_commands.describe(ticket_id="チケットID")
    @app_commands.default_permissions(administrator=True)
    async def pay_check(
        self,
        interaction: discord.Interaction,
        ticket_id: int
    ) -> None:
        if not config.PAYPAY_API_KEY:
            await interaction.response.send_message(
                "❌ PayPay APIが設定されていません。", ephemeral=True
            )
            return

        ticket = db.get_ticket(ticket_id)
        if not ticket or not ticket["payment_ref"]:
            await interaction.response.send_message(
                "❌ チケットにPayPayのPayment IDが紐づいていません。", ephemeral=True
            )
            return

        await interaction.response.defer(ephemeral=True)

        api_amount = await verifier._verify_via_api(ticket["payment_ref"])

        if api_amount is not None and api_amount >= ticket["expected_amount"]:
            db.update_ticket_status(ticket_id, "paid", paid_amount=api_amount)
            db.log_payment(ticket_id, api_amount, ticket["payment_ref"])

            product = db.get_product(ticket["product_id"])
            product_name = product["name"] if product else "N/A"

            await interaction.followup.send(
                f"✅ PayPay APIで支払い確認: ¥{api_amount:,}\n"
                f"📦 商品 **{product_name}** の発送準備をお願いします。",
                ephemeral=True
            )
        else:
            await interaction.followup.send(
                f"ℹ️ 支払いはまだ確認できませんでした。\n"
                f"検出金額: {f'¥{api_amount:,}' if api_amount else 'N/A'}",
                ephemeral=True
            )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(PayPay(bot))
