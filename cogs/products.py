"""商品管理 Cog — 登録・陳列・編集"""

import logging
import discord
from discord.ext import commands
from discord import app_commands

import config
import database as db

log = logging.getLogger("shop-bot.products")


class ProductModal(discord.ui.Modal, title="商品を登録"):
    """商品登録用モーダル"""

    name = discord.ui.TextInput(
        label="商品名",
        placeholder="例: 限定Tシャツ Mサイズ",
        max_length=100
    )
    price = discord.ui.TextInput(
        label="価格（円）",
        placeholder="例: 3000",
        max_length=10
    )
    description = discord.ui.TextInput(
        label="商品説明",
        style=discord.TextStyle.paragraph,
        placeholder="例: 未使用品です。送料込み。",
        max_length=1000,
        required=False
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            price = int(self.price.value)
            if price <= 0:
                await interaction.response.send_message(
                    "❌ 価格は1以上の整数で入力してください。", ephemeral=True
                )
                return
        except ValueError:
            await interaction.response.send_message(
                "❌ 価格は整数で入力してください。", ephemeral=True
            )
            return

        product_id = db.add_product(
            name=self.name.value,
            description=self.description.value,
            price=price,
        )
        log.info(f"Product #{product_id} registered by {interaction.user}")

        await interaction.response.send_message(
            f"✅ 商品を登録しました！（ID: `{product_id}`）\n"
            f"続けて画像を添付するには `/product_image {product_id}` を使ってください。",
            ephemeral=True
        )


class Products(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    # --- 商品登録コマンド ---

    @app_commands.command(name="product_add", description="新規商品を登録する")
    @app_commands.default_permissions(administrator=True)
    async def product_add(self, interaction: discord.Interaction) -> None:
        modal = ProductModal()
        await interaction.response.send_modal(modal)

    # --- 画像添付コマンド ---

    @app_commands.command(name="product_image", description="登録済み商品に画像を添付する")
    @app_commands.describe(product_id="商品ID", image="添付する画像")
    @app_commands.default_permissions(administrator=True)
    async def product_image(
        self,
        interaction: discord.Interaction,
        product_id: int,
        image: discord.Attachment
    ) -> None:
        product = db.get_product(product_id)
        if not product:
            await interaction.response.send_message(
                f"❌ 商品ID `{product_id}` が見つかりません。", ephemeral=True
            )
            return

        if not image.content_type or not image.content_type.startswith("image/"):
            await interaction.response.send_message(
                "❌ 画像ファイルを添付してください。", ephemeral=True
            )
            return

        conn = db.get_connection()
        conn.execute(
            "UPDATE products SET image_url = ? WHERE id = ?",
            (image.url, product_id)
        )
        conn.commit()
        conn.close()

        await interaction.response.send_message(
            f"✅ 商品 `{product['name']}` に画像を添付しました。",
            ephemeral=True
        )

    # --- 商品陳列コマンド ---

    @app_commands.command(name="product_display", description="商品を陳列チャンネルに投稿する")
    @app_commands.describe(product_id="商品ID")
    @app_commands.default_permissions(administrator=True)
    async def product_display(
        self,
        interaction: discord.Interaction,
        product_id: int
    ) -> None:
        product = db.get_product(product_id)
        if not product:
            await interaction.response.send_message(
                f"❌ 商品ID `{product_id}` が見つかりません。", ephemeral=True
            )
            return

        display_channel = interaction.guild.get_channel(config.PRODUCT_DISPLAY_CHANNEL_ID) if interaction.guild else None
        if not display_channel:
            await interaction.response.send_message(
                "❌ 陳列チャンネルが見つかりません。管理者に確認してください。", ephemeral=True
            )
            return

        embed = discord.Embed(
            title=product["name"],
            description=product["description"] or "説明なし",
            color=discord.Color.gold()
        )
        embed.add_field(name="💰 価格", value=f"¥{product['price']:,}", inline=True)
        embed.add_field(name="🆔 商品ID", value=str(product["id"]), inline=True)
        embed.set_footer(text="購入するには /ticket_create を使ってください")

        if product["image_url"]:
            embed.set_image(url=product["image_url"])

        view = BuyButton(product_id=product["id"])

        await display_channel.send(embed=embed, view=view)
        await interaction.response.send_message(
            f"✅ 商品 `{product['name']}` を陳列チャンネルに投稿しました。",
            ephemeral=True
        )

    # --- 商品一覧コマンド ---

    @app_commands.command(name="product_list", description="登録済みの有効な商品一覧を表示する")
    async def product_list(self, interaction: discord.Interaction) -> None:
        products = db.get_active_products()
        if not products:
            await interaction.response.send_message(
                "📭 現在登録されている商品はありません。", ephemeral=True
            )
            return

        embeds = []
        for p in products:
            embed = discord.Embed(
                title=f"#{p['id']} {p['name']}",
                description=p["description"] or "説明なし",
                color=discord.Color.blue()
            )
            embed.add_field(name="価格", value=f"¥{p['price']:,}", inline=True)
            embed.add_field(name="登録日", value=p["created_at"][:10], inline=True)
            if p["image_url"]:
                embed.set_thumbnail(url=p["image_url"])
            embeds.append(embed)

        await interaction.response.send_message(embeds=embeds[:10], ephemeral=True)

    # --- 商品削除（非表示）コマンド ---

    @app_commands.command(name="product_remove", description="商品を無効化する")
    @app_commands.describe(product_id="商品ID")
    @app_commands.default_permissions(administrator=True)
    async def product_remove(
        self,
        interaction: discord.Interaction,
        product_id: int
    ) -> None:
        product = db.get_product(product_id)
        if not product:
            await interaction.response.send_message(
                f"❌ 商品ID `{product_id}` が見つかりません。", ephemeral=True
            )
            return

        db.deactivate_product(product_id)
        await interaction.response.send_message(
            f"✅ 商品 `{product['name']}` を無効化しました。",
            ephemeral=True
        )


class BuyButton(discord.ui.View):
    """陳列メッセージに付ける「購入する」ボタン"""

    def __init__(self, product_id: int) -> None:
        super().__init__(timeout=None)
        self.product_id = product_id

    @discord.ui.button(label="🛒 購入する", style=discord.ButtonStyle.success, custom_id="buy_button")
    async def buy(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        await interaction.response.send_message(
            f"✅ 商品ID `{self.product_id}` の購入を進めます！\n"
            f"チケット作成チャンネルで `/ticket_create product_id:{self.product_id}` を実行してください。",
            ephemeral=True
        )


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Products(bot))
