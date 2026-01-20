import asyncio
import json
from telegram import Bot

async def test_telegram():
    # Load secrets
    try:
        with open("secrets.json", "r") as f:
            secrets = json.load(f)
    except FileNotFoundError:
        print("Error: secrets.json not found.")
        return

    token = secrets.get("TELEGRAM_BOT_TOKEN")
    chat_id = secrets.get("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        print("Error: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is missing in secrets.json")
        return

    print(f"--- Telegram Connection Test ---")
    print(f"Using Token: {token[:10]}...{token[-5:]}")
    print(f"Using Chat ID: {chat_id}")
    
    # Force integer conversion for testing
    try:
        final_chat_id = int(chat_id)
        print(f"Converted Chat ID to integer: {final_chat_id}")
    except:
        final_chat_id = chat_id
        print(f"Using Chat ID as string: {final_chat_id}")

    bot = Bot(token=token)
    
    try:
        async with bot:
            print("Connecting to Telegram...")
            me = await bot.get_me()
            print(f"Bot info: @{me.username} ({me.first_name})")
            
            print("Sending test message...")
            message = await bot.send_message(
                chat_id=final_chat_id, 
                text="🚀 <b>Test successful!</b>\nYour LinkedIn Bot is now connected to your phone.",
                parse_mode='HTML'
            )
            print(f"Success! Message sent at {message.date}")
            
    except Exception as e:
        print(f"\n❌ FAILED to send message.")
        print(f"Error type: {type(e).__name__}")
        print(f"Error details: {e}")
        
        if "Chat not found" in str(e):
            print("\nPROBABLE CAUSE: Your Bot doesn't know you yet.")
            print("FIX: Go to Telegram, search for your bot, and press the [START] button.")
        elif "Unauthorized" in str(e):
            print("\nPROBABLE CAUSE: Your Bot Token is invalid.")
            print("FIX: Double check the token you got from @BotFather.")

if __name__ == "__main__":
    asyncio.run(test_telegram())



