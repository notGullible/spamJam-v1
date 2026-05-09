import argparse
import gc
import json
import logging
import os
import shutil
import sys
from collections import Counter

import numpy as np
import pandas as pd
import torch
from datasets import Dataset
from onnxruntime.transformers.optimizer import optimize_model
from sklearn.metrics import accuracy_score, f1_score, precision_score, recall_score
from sklearn.model_selection import train_test_split
from transformers import (
    AutoConfig,
    AutoModelForSequenceClassification,
    AutoTokenizer,
    DataCollatorWithPadding,
    Trainer,
    TrainingArguments,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger(__name__)

SM_MODEL_DIR = os.environ.get("SM_MODEL_DIR", "/opt/ml/model")
SM_CHANNEL_TRAIN = os.environ.get("SM_CHANNEL_TRAIN", "/opt/ml/input/data/train")
SM_OUTPUT_DATA_DIR = os.environ.get("SM_OUTPUT_DATA_DIR", "/opt/ml/output")
SM_HYPERPARAMETERS_FILE = "/opt/ml/input/config/hyperparameters.json"

LABELS_MAP = {"spam": 1, "not spam": 0, "ham": 0}
ID2LABEL = {0: "not spam", 1: "spam"}
LABEL2ID = {"not spam": 0, "spam": 1}


def load_hyperparameters():
    if not os.path.exists(SM_HYPERPARAMETERS_FILE):
        return {}
    with open(SM_HYPERPARAMETERS_FILE) as f:
        raw = json.load(f)
    return {k: json.loads(v) if isinstance(v, str) else v for k, v in raw.items()}


def load_training_data(input_dir):
    csv_files = [f for f in os.listdir(input_dir) if f.endswith(".csv")]
    if not csv_files:
        raise FileNotFoundError(f"No CSV files found in {input_dir}")
    dfs = [pd.read_csv(os.path.join(input_dir, f)) for f in csv_files]
    df = pd.concat(dfs, ignore_index=True)
    logger.info(f"Loaded {len(df)} rows from {len(csv_files)} CSV file(s)")
    return df


def compute_metrics(eval_pred):
    logits, labels = eval_pred
    predictions = np.argmax(logits, axis=-1)
    return {
        "accuracy": accuracy_score(labels, predictions),
        "precision": precision_score(labels, predictions, average="weighted", zero_division=0),
        "recall": recall_score(labels, predictions, average="weighted", zero_division=0),
        "f1": f1_score(labels, predictions, average="weighted", zero_division=0),
    }


def train(args):
    hps = load_hyperparameters()

    model_name = hps.get("model_name", args.model_name)
    text_column = hps.get("text_column", args.text_column)
    label_column = hps.get("label_column", args.label_column)
    num_labels = int(hps.get("num_labels", args.num_labels))
    num_hidden_layers = int(hps.get("num_hidden_layers", args.num_hidden_layers))
    max_length = int(hps.get("max_length", args.max_length))
    epochs = int(hps.get("epochs", args.epochs))
    train_batch_size = int(hps.get("train_batch_size", args.train_batch_size))
    eval_batch_size = int(hps.get("eval_batch_size", args.eval_batch_size))
    learning_rate = float(hps.get("learning_rate", args.learning_rate))
    weight_decay = float(hps.get("weight_decay", args.weight_decay))
    eval_ratio = float(hps.get("eval_ratio", args.eval_ratio))
    gradient_accumulation_steps = int(hps.get("gradient_accumulation_steps", args.gradient_accumulation_steps))
    fp16_raw = hps.get("fp16", args.fp16)
    fp16 = str(fp16_raw).lower() == "true"

    logger.info(f"Model: {model_name}")
    logger.info(f"Hidden layers: {num_hidden_layers}")
    logger.info(f"FP16: {fp16}")
    logger.info(f"Epochs={epochs}, batch_size={train_batch_size}, lr={learning_rate}, grad_accum={gradient_accumulation_steps}")

    # ── Load and prepare data ──
    df = load_training_data(SM_CHANNEL_TRAIN)
    if text_column not in df.columns or label_column not in df.columns:
        raise ValueError(
            f"CSV must contain columns '{text_column}' and '{label_column}'. "
            f"Found: {list(df.columns)}"
        )

    df = df.dropna(subset=[text_column, label_column])
    df[label_column] = df[label_column].str.strip().str.lower().map(LABELS_MAP).fillna(df[label_column]).astype(int)

    logger.info(f"Total samples: {len(df)}")
    logger.info(f"Class distribution: {dict(Counter(df[label_column]))}")
    logger.info(f"Spam ratio: {df[label_column].mean():.1%}")

    # ── Stratified split ──
    train_df, eval_df = train_test_split(
        df, test_size=eval_ratio, stratify=df[label_column], random_state=42
    )
    logger.info(f"Train: {len(train_df)}, Eval: {len(eval_df)}")

    train_df = train_df.rename(columns={text_column: "text", label_column: "labels"})
    eval_df = eval_df.rename(columns={text_column: "text", label_column: "labels"})

    train_dataset = Dataset.from_pandas(train_df[["text", "labels"]])
    eval_dataset = Dataset.from_pandas(eval_df[["text", "labels"]])

    # ── Tokenizer ──
    tokenizer = AutoTokenizer.from_pretrained(model_name)
    if "[LINK]" not in tokenizer.get_vocab():
        tokenizer.add_tokens(["[LINK]"])
        logger.info("Added [LINK] token to tokenizer")

    def tokenize_fn(examples):
        return tokenizer(
            examples["text"],
            padding="max_length",
            truncation=True,
            max_length=max_length,
        )

    train_dataset = train_dataset.map(tokenize_fn, batched=True, remove_columns=["text"])
    eval_dataset = eval_dataset.map(tokenize_fn, batched=True, remove_columns=["text"])

    # ── Model ──
    config = AutoConfig.from_pretrained(model_name)
    config.num_hidden_layers = num_hidden_layers
    if hasattr(config, "layer_types") and config.layer_types:
        config.layer_types = config.layer_types[:num_hidden_layers]
    config.num_labels = num_labels
    config.id2label = ID2LABEL
    config.label2id = LABEL2ID

    model = AutoModelForSequenceClassification.from_pretrained(model_name, config=config)
    model.resize_token_embeddings(len(tokenizer))

    # ── Freeze encoder, train only classifier head ──
    for param in model.base_model.parameters():
        param.requires_grad = False

    trainable_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
    all_params = sum(p.numel() for p in model.parameters())
    logger.info(f"Trainable params: {trainable_params:,} / {all_params:,} ({100*trainable_params/all_params:.2f}%)")

    # ── Data collator ──
    data_collator = DataCollatorWithPadding(tokenizer=tokenizer)

    # ── Training args ──
    training_args = TrainingArguments(
        output_dir=SM_OUTPUT_DATA_DIR,
        num_train_epochs=epochs,
        per_device_train_batch_size=train_batch_size,
        per_device_eval_batch_size=eval_batch_size,
        learning_rate=learning_rate,
        weight_decay=weight_decay,
        gradient_accumulation_steps=gradient_accumulation_steps,
        fp16=fp16,
        eval_strategy="steps",
        eval_steps=100,
        save_strategy="steps",
        save_steps=100,
        load_best_model_at_end=True,
        metric_for_best_model="eval_f1",
        greater_is_better=True,
        logging_steps=100,
        disable_tqdm=True,
    )

    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=train_dataset,
        eval_dataset=eval_dataset,
        data_collator=data_collator,
        processing_class=tokenizer,
        compute_metrics=compute_metrics,
    )

    # ── Train ──
    logger.info("Starting training...")
    trainer.train()
    logger.info("Training complete")

    # ── Final evaluation ──
    logger.info("Running final evaluation...")
    eval_results = trainer.evaluate()
    logger.info(f"Final eval: accuracy={eval_results.get('eval_accuracy', 0):.4f}, f1={eval_results.get('eval_f1', 0):.4f}")

    # Print metrics in SageMaker-parseable format
    for metric_name, value in eval_results.items():
        print(f"{metric_name}: {value}")

    # ── Save eval stats ──
    eval_stats_path = os.path.join(SM_MODEL_DIR, "eval_stats.json")
    with open(eval_stats_path, "w") as f:
        json.dump(eval_results, f, indent=2)
    logger.info(f"Saved eval stats to {eval_stats_path}")

    # ── Save fine-tuned model to temp dir for ONNX export ──
    temp_dir = os.path.join(SM_OUTPUT_DATA_DIR, "temp_model")
    if os.path.exists(temp_dir):
        shutil.rmtree(temp_dir)
    os.makedirs(temp_dir, exist_ok=True)

    logger.info("Saving fine-tuned model to temp dir...")
    trainer.save_model(temp_dir)
    tokenizer.save_pretrained(temp_dir)

    # ── ONNX export via torch.onnx.export ──
    logger.info("Exporting model to ONNX...")
    export_model = AutoModelForSequenceClassification.from_pretrained(temp_dir)
    export_model.eval()

    dummy_input_ids = torch.ones(1, max_length, dtype=torch.long)
    dummy_attention_mask = torch.ones(1, max_length, dtype=torch.long)
    dummy_inputs = {"input_ids": dummy_input_ids, "attention_mask": dummy_attention_mask}

    onnx_export_path = os.path.join(SM_OUTPUT_DATA_DIR, "model_raw.onnx")
    torch.onnx.export(
        export_model,
        (dummy_inputs["input_ids"], dummy_inputs["attention_mask"]),
        onnx_export_path,
        input_names=["input_ids", "attention_mask"],
        output_names=["logits"],
        dynamic_axes={
            "input_ids": {0: "batch_size", 1: "sequence_length"},
            "attention_mask": {0: "batch_size", 1: "sequence_length"},
            "logits": {0: "batch_size"},
        },
        opset_version=17,
        do_constant_folding=True,
    )
    logger.info(f"Raw ONNX export complete: {onnx_export_path}")

    # ── Graph optimization ──
    logger.info("Optimizing ONNX graph...")
    export_config = AutoConfig.from_pretrained(temp_dir)
    num_heads = export_config.num_attention_heads
    hidden_size = export_config.hidden_size
    logger.info(f"Optimizer config: num_heads={num_heads}, hidden_size={hidden_size}")

    os.makedirs(SM_MODEL_DIR, exist_ok=True)
    optimized_model_path = os.path.join(SM_MODEL_DIR, "model.onnx")

    try:
        optimized = optimize_model(
            onnx_export_path,
            model_type="bert",
            num_heads=num_heads,
            hidden_size=hidden_size,
            use_gpu=False,
            opt_level=2,
            only_onnxruntime=False,
        )
        optimized.save_model_to_file(optimized_model_path)
        logger.info("Graph optimization successful")
    except Exception as e:
        logger.warning(f"Graph optimization failed ({e}), using raw ONNX")
        import onnx
        onnx_model = onnx.load(onnx_export_path)
        onnx.save(onnx_model, optimized_model_path)

    model_size_mb = os.path.getsize(optimized_model_path) / (1024 * 1024)
    logger.info(f"Optimized ONNX model: {model_size_mb:.2f} MB saved to {optimized_model_path}")

    # ── Save tokenizer + config + labels ──
    tokenizer.save_pretrained(SM_MODEL_DIR)
    export_config.save_pretrained(SM_MODEL_DIR)

    label_map_path = os.path.join(SM_MODEL_DIR, "label_map.json")
    with open(label_map_path, "w") as f:
        json.dump({"label2id": LABEL2ID, "id2label": ID2LABEL}, f)
    logger.info(f"Saved label map to {label_map_path}")

    # ── Cleanup temp files ──
    logger.info("Cleaning up temp files...")
    shutil.rmtree(temp_dir, ignore_errors=True)
    if os.path.exists(onnx_export_path):
        os.remove(onnx_export_path)
    if os.path.exists(onnx_export_path + ".data"):
        os.remove(onnx_export_path + ".data")
    gc.collect()

    logger.info("Pipeline complete. Only ONNX model saved to S3.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--model_name", type=str, default="answerdotai/ModernBERT-base")
    parser.add_argument("--text_column", type=str, default="Msg")
    parser.add_argument("--label_column", type=str, default="Label")
    parser.add_argument("--num_labels", type=int, default=2)
    parser.add_argument("--num_hidden_layers", type=int, default=3)
    parser.add_argument("--max_length", type=int, default=128)
    parser.add_argument("--epochs", type=int, default=2)
    parser.add_argument("--train_batch_size", type=int, default=1)
    parser.add_argument("--eval_batch_size", type=int, default=2)
    parser.add_argument("--learning_rate", type=float, default=5e-5)
    parser.add_argument("--weight_decay", type=float, default=0.01)
    parser.add_argument("--eval_ratio", type=float, default=0.3)
    parser.add_argument("--gradient_accumulation_steps", type=int, default=8)
    parser.add_argument("--fp16", type=str, default="false")
    train(parser.parse_args())