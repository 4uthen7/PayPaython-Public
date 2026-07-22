"""チケット管理 Cog — 作成・個別チャンネル・権限制御"""

import logging
import discord
from discord.ext import commands
from discord import app_commands

import config
import database as db

log = logging.getLogger("shop-bot.tickets")


class TicketView(discord.ui.View):
    """チケットチャンネル内の操作パネル"""

    def __init__(self, ticket_id: int) -> None:
        super().__init__(timeout=None)
        self.ticket_id = ticket_id

    @discord.ui.button(label="💰 PayPayで支払う", style=discord.ButtonStyle.primary, emoji="💳")
    async def pay(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = db.get_ticket(self.ticket_id)
        if not ticket:
            await interaction.response.send_message("❌ チケットが見つかりません。", ephemeral=True)
            return

        if ticket["status"] == "paid":
            await interaction.response.send_message("✅ このチケットは支払い済みです。", ephemeral=True)
            return

        await interaction.response.send_message(
            "💳 **PayPayで支払う**\n\n"
            "1. 以下のPayPayリンクを開いてください\n"
            f"2. 金額 **¥{ticket['expected_amount']:,}** を送金してください\n"
            f"3. 送金完了後、送金完了画面のURLをこのチャンネルに貼り付けてください\n\n"
            f"🔗 {ticket['paypay_link'] or '(リンク未設定)'}\n\n"
            f"または `/pay_confirm ticket_id:{self.ticket_id} url:送金完了URL` を使用してください。",
            ephemeral=True
        )

    @discord.ui.button(label="❌ キャンセル", style=discord.ButtonStyle.danger)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        ticket = db.get_ticket(self.ticket_id)
        if not ticket:
            await interaction.response.send_message("❌ チケットが見つかりません。", ephemeral=True)
            return

        is_owner = interaction.user.id == config.OWNER_USER_ID
        is_buyer = interaction.user.id == ticket["buyer_id"]
        has_admin_role = interaction.guild and any(
            r.id == config.ADMIN_ROLE_ID for r in interaction.user.roles
        ) if interaction.guild else False

        if not (is_owner or is_buyer or has_admin_role):
            await interaction.response.send_message(
                "❌ このチケットをキャンセルする権限がありません。", ephemeral=True
            )
            return

        db.update_ticket_status(self.ticket_id, "cancelled")

        await interaction.response.send_message(
            f"🚫 チケット `#{self.ticket_id}` をキャンセルしました。\n"
            "このチャンネルは5分後に削除されます。"
        )

        # チャンネル削除を遅延実行
        if interaction.channel:
            import asyncio
            await asyncio.sleep(300)  # 5分
            try:
                await interaction.channel.delete(reason="チケットキャンセル")
            except discord.Forbidden:
                pass


class Tickets(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # --- チケット作成 ---

    @app_commands.command(name="ticket_create", description="購入チケットを作成する")
    @app_commands.describe(product_id="購入する商品のID")
    async def ticket_create(
        self,
        interaction: discord.Interaction,
        product_id: int
    ) -> None:
        product = db.get_product(product_id)
        if not product or not product["is_active"]:
            await interaction.response.send_message(
                "❌ 指定された商品が見つからないか、販売終了しています。", ephemeral=True
            )
            return

        guild = interaction.guild
        if not guild:
            await interaction.response.send_message(
                "❌ サーバー内でのみ使用できます。", ephemeral=True
            )
            return

        buyer = interaction.user
        owner = guild.get_member(config.OWNER_USER_ID)

        # チケットカテゴリを取得
        category = guild.get_channel(config.TICKET_CATEGORY_ID)
        if not category or not isinstance(category, discord.CategoryChannel):
            await interaction.response.send_message(
                "❌ チケットカテゴリが設定されていません。", ephemeral=True
            )
            return

        # 権限設定: buyer + owner + admin role のみ閲覧可能
        overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=False),
            buyer: discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                attach_files=True
            ),
        }
        if owner:
            overwrites[owner] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True
            )

        admin_role = guild.get_role(config.ADMIN_ROLE_ID)
        if admin_role:
            overwrites[admin_role] = discord.PermissionOverwrite(
                view_channel=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True
            )

        # チャンネル名
        channel_name = f"ticket-{buyer.name}-{product['name'][:20]}"
        channel_name = "".join(c if c.isalnum() or c in "-_" else "-" for c in channel_name).lower()[:50]

        try:
            channel = await guild.create_text_channel(
                name=channel_name,
                category=category,
                overwrites=overwrites,
                topic=f"Ticket for product #{product_id} — Buyer: {buyer.display_name}",
                reason=f"Ticket created by {buyer}"
            )
        except discord.Forbidden:
            await interaction.response.send_message(
                "❌ Botにチャンネル作成権限がありません。", ephemeral=True
            )
            return

        # DBにチケット登録
        ticket_id = db.create_ticket(
            product_id=product_id,
            buyer_id=buyer.id,
            expected_amount=product["price"],
            channel_id=channel.id
        )

        # チケットチャンネルに案内メッセージ
        embed = discord.Embed(
            title=f"🎫 チケット #{ticket_id}",
            description=f"**{product['name']}** の購入手続き",
            color=discord.Color.green()
        )
        embed.add_field(name="購入者", value=buyer.mention, inline=True)
        embed.add_field(name="金額", value=f"¥{product['price']:,}", inline=True)
        embed.add_field(name="ステータス", value="🟡 支払い待ち", inline=True)
        embed.set_footer(text="PayPayでのお支払いをお願いします。")

        if product["image_url"]:
            embed.set_thumbnail(url=product["image_url"])

        view = TicketView(ticket_id=ticket_id)
        await channel.send(
            content=f"{buyer.mention} {owner.mention if owner else ''}",
            embed=embed,
            view=view
        )

        await interaction.response.send_message(
            f"✅ チケットを作成しました！ {channel.mention}",
            ephemeral=True
        )

        log.info(f"Ticket #{ticket_id} created: channel={channel.id}, buyer={buyer.id}, product={product_id}")

    # --- チケット一覧（管理者用）---

    @app_commands.command(name="ticket_list", description="アクティブなチケット一覧を表示する")
    @app_commands.default_permissions(administrator=True)
    async def ticket_list(self, interaction: discord.Interaction) -> None:
        tickets = db.get_open_tickets()
        if not tickets:
            await interaction.response.send_message("📭 アクティブなチケットはありません。", ephemeral=True)
            return

        embed = discord.Embed(
            title="🎫 アクティブチケット一覧",
            color=discord.Color.blue()
        )

        for t in tickets:
            product = db.get_product(t["product_id"])
            product_name = product["name"] if product else f"ID:{t['product_id']}"
            buyer = interaction.guild.get_member(t["buyer_id"]) if interaction.guild else None
            buyer_name = buyer.display_name if buyer else f"User:{t['buyer_id']}"

            status_emoji = {
                "pending": "⚪",
                "awaiting_payment": "🟡",
                "payment_submitted": "🔵",
            }.get(t["status"], "⚪")

            embed.add_field(
                name=f"#{t['id']} {status_emoji} {product_name}",
                value=f"購入者: {buyer_name} | ¥{t['expected_amount']:,} | {t['status']}",
                inline=False
            )

        await interaction.response.send_message(embed=embed, ephemeral=True)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Tickets(bot))
