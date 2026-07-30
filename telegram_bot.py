import asyncio
import html
from pathlib import Path
from telegram import Bot

class TelegramNotifier:
    def __init__(self, token, chat_id):
        self.bot = Bot(token=token)
        # Ensure chat_id is an integer if it's a numeric string
        try:
            self.chat_id = int(chat_id)
        except (ValueError, TypeError):
            self.chat_id = chat_id

    async def send_message(self, text):
        try:
            print(f"  [Telegram] Attempting to send message to Chat ID: {self.chat_id}")
            async with self.bot:
                await self.bot.send_message(chat_id=self.chat_id, text=text, parse_mode='HTML')
        except Exception as e:
            print(f"Error sending telegram message: {e}")
            if "Chat not found" in str(e):
                print(f"  [Tip] Make sure you have sent /start to your bot at t.me/asaelbarilan_bot")

    async def send_document(self, file_path, caption=None):
        """Send a generated CV as a Telegram document."""
        path = Path(file_path)
        if not path.is_file():
            print(f"  [Telegram] Document not found: {path}")
            return False
        try:
            async with self.bot:
                with path.open("rb") as document:
                    await self.bot.send_document(
                        chat_id=self.chat_id,
                        document=document,
                        filename=path.name,
                        caption=html.escape(caption or ""),
                        parse_mode="HTML",
                    )
            print(f"  [Telegram] Sent document: {path.name}")
            return True
        except Exception as e:
            print(f"Error sending Telegram document: {e}")
            return False

    async def send_job_notification(self, job_details, contacts=None, analysis=None):
        status_emoji = "✅"
        if analysis and isinstance(analysis, dict):
            status = analysis.get("status", "")
            if status in {"Fixable Match", "Stretch Match"}:
                status_emoji = "🛠️"
            elif status == "Poor Match":
                status_emoji = "⚠️"

        message = f"{status_emoji} <b>New Job Found!</b>\n\n"
        message += f"<b>Title:</b> {html.escape(str(job_details['title']))}\n"
        message += f"<b>Company:</b> {html.escape(str(job_details['company']))}\n"
        message += f"<b>Link:</b> {html.escape(str(job_details['link']))}\n"
        
        if analysis:
            if isinstance(analysis, dict):
                message += f"\n<b>Status:</b> {html.escape(str(analysis.get('status', 'N/A')))}\n"
                if analysis.get("fit_score") is not None:
                    message += f"<b>Fit Score:</b> {int(analysis['fit_score'])}/10\n"
                if analysis.get("strengths"):
                    message += "\n<b>Matching Strengths:</b>\n"
                    for strength in analysis["strengths"]:
                        message += f"- {html.escape(str(strength))}\n"
                message += f"\n<b>AI Reasoning:</b>\n{html.escape(str(analysis.get('reasoning', 'N/A')))}\n"
                
                if analysis.get('missing_hard'):
                    message += f"\n<b>🛑 Hard Gaps (Cannot Fix):</b>\n{html.escape(str(analysis.get('missing_hard')))}\n"
                
                if analysis.get('fixable'):
                    message += f"\n<b>🔧 Fixable Gaps / Skills to Emphasize:</b>\n{html.escape(str(analysis.get('fixable')))}\n"
                
                if analysis.get('tweak_guide'):
                    message += f"\n<b>📝 CV Tweak Guide:</b>\n{html.escape(str(analysis.get('tweak_guide')))}\n"
            else:
                message += f"\n<b>AI Fit Analysis:</b>\n{html.escape(str(analysis))}\n"
        
        if contacts:
            message += f"\n<b>Potential Contacts:</b>\n"
            for contact in contacts:
                message += (
                    f"- {html.escape(str(contact['name']))}: "
                    f"{html.escape(str(contact['profile_link']))}\n"
                )
        
        await self.send_message(message)
