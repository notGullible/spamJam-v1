import csv
import subprocess
import sys
import time

CSV_FILE = "removed_links-final_merged_dataset.csv"        # path to your CSV file
SENDER_NUMBER = "5551234567" # fake sender number
DELAY = 0.25                    # seconds between messages (avoid flooding)
EMULATOR_ID = "emulator-5554" # > adb devices

def read_all_rows(filepath:str) -> list[str]:
    messages:list[str] = []
    with open(filepath, newline='', encoding='utf-8') as f:
        reader = csv.reader(f)
        for row in reader:
            if any(row):  # skip empty rows
                messages.append(', '.join(row))
    return messages

def send_sms(message:str, sender:str=SENDER_NUMBER):
    # truncate if over 160 chars
    # if len(message) > 160:
    #     message = message[:157] + "..."

    result = subprocess.run(
        ["adb", "-s", EMULATOR_ID, "emu", "sms", "send", sender, message],
        capture_output=True,
        text=True
    )
    return result.returncode == 0, result.stderr

def main():
    messages = read_all_rows(CSV_FILE)

    if not messages:
        print("❌ No messages found in CSV file.")
        sys.exit(1)

    total = len(messages)
    print(f"📨 Found {total} messages. Starting to send...\n")

    send_count = int(input("Enter count > "))
    success_count = 0
    fail_count = 0

    count = 1
    # for i, message in enumerate(messages, start=1):
    while success_count != send_count:
        print(f"[{success_count}/{total}] Sending: {messages[count][:60]}{'...' if len(messages[count]) > 60 else ''}")
        success, error = send_sms(messages[count])

        if success:
            print(f"  ✅ Sent")
            success_count += 1
        else:
            print(f"  ❌ Failed — {error.strip()}")
            fail_count += 1

        count += 1
        if count < total:
            time.sleep(DELAY)  # wait between messages

    print(f"\n📊 Done! {success_count} sent, {fail_count} failed out of {total} total.")

if __name__ == "__main__":
    main()