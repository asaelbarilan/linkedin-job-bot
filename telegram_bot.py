import asyncio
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

    async def send_job_notification(self, job_details, contacts=None, analysis=None):
        status_emoji = "✅"
        if analysis and isinstance(analysis, dict):
            if analysis.get('status') == "Fixable Match":
                status_emoji = "🛠️"

        message = f"{status_emoji} <b>New Job Found!</b>\n\n"
        message += f"<b>Title:</b> {job_details['title']}\n"
        message += f"<b>Company:</b> {job_details['company']}\n"
        message += f"<b>Link:</b> {job_details['link']}\n"
        
        if analysis:
            if isinstance(analysis, dict):
                message += f"\n<b>Status:</b> {analysis.get('status', 'N/A')}\n"
                message += f"\n<b>AI Reasoning:</b>\n{analysis.get('reasoning', 'N/A')}\n"
                
                if analysis.get('missing_hard'):
                    message += f"\n<b>🛑 Hard Gaps (Cannot Fix):</b>\n{analysis.get('missing_hard')}\n"
                
                if analysis.get('fixable'):
                    message += f"\n<b>🔧 Skills to Add/Emphasize:</b>\n{analysis.get('fixable')}\n"
                
                if analysis.get('tweak_guide'):
                    message += f"\n<b>📝 CV Tweak Guide:</b>\n{analysis.get('tweak_guide')}\n"
            else:
                message += f"\n<b>AI Fit Analysis:</b>\n{analysis}\n"
        
        if contacts:
            message += f"\n<b>Potential Contacts:</b>\n"
            for contact in contacts:
                message += f"- {contact['name']}: {contact['profile_link']}\n"
        
        await self.send_message(message)

