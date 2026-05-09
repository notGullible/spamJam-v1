import os
import pandas as pd
import matplotlib.pyplot as plt

# =========================
# CONFIG
# =========================
SPAM_DIR = "E:\College\Sem-8\Data\India-Data\IIIT-D_SMS_Dataset\IIIT-D_SMS_Dataset\Spam SMSes"
HAM_DIR = "E:\College\Sem-8\Data\India-Data\IIIT-D_SMS_Dataset\IIIT-D_SMS_Dataset\Ham SMSes"

EXTERNAL_CSV = "E:\College\Sem-8\Data\juniorlive_kaggle_spam_ham_india.csv"     # other CSV to merge
OUTPUT_DIR = "./"

INITIAL_CSV = os.path.join(OUTPUT_DIR, "IITD_SMS.csv")
FINAL_CSV = os.path.join(OUTPUT_DIR, "final_merged_dataset.csv")
HISTOGRAM_PATH = os.path.join(OUTPUT_DIR, "label_distribution.png")

os.makedirs(OUTPUT_DIR, exist_ok=True)

# =========================
# STEP 1: READ TXT FILES
# =========================
data = []

def read_folder(folder_path, label):
    for filename in os.listdir(folder_path):
        if filename.lower().endswith(".txt"):
            file_path = os.path.join(folder_path, filename)
            try:
                with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                    content = f.read().strip()
                    data.append({
                        "Msg": content,
                        "Label": label
                    })
            except Exception as e:
                print(f"Failed to read {file_path}: {e}")

read_folder(SPAM_DIR, "spam")
read_folder(HAM_DIR, "ham")

df_folders = pd.DataFrame(data)

# Save initial CSV from folders
df_folders.to_csv(INITIAL_CSV, index=False)
print(f"Saved folder dataset to: {INITIAL_CSV}")

# =========================
# STEP 2: LOAD EXTERNAL CSV
# =========================
df_external = pd.read_csv(EXTERNAL_CSV)

# Sanity check for required columns
required_cols = {"Msg", "Label"}
if not required_cols.issubset(df_external.columns):
    raise ValueError(f"External CSV must contain columns: {required_cols}")

# =========================
# STEP 3: MERGE DATASETS
# =========================
df_final = pd.concat([df_folders, df_external], ignore_index=True)

# Save final merged CSV
df_final.to_csv(FINAL_CSV, index=False)
print(f"Saved final merged dataset to: {FINAL_CSV}")

# =========================
# STEP 4: LABEL DISTRIBUTION HISTOGRAM
# =========================
label_counts = df_final["Label"].value_counts()
print(f"Total Values: {label_counts.sum()}")

plt.figure()
label_counts.plot(kind="bar")
plt.title("Label Distribution")
plt.xlabel("Label")
plt.ylabel("Count")
plt.tight_layout()
plt.savefig(HISTOGRAM_PATH)
plt.close()

print(f"Saved label distribution histogram to: {HISTOGRAM_PATH}")

print("\nDone. Dataset built, merged, and visualized. The machine lives another day.")
