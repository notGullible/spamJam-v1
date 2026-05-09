## V1

### Specifications:
- Uses Truncated ModernBERT architecture.
- Architecture:
    - 4 ModernBert Layer
        - 1 input embedding 
        - 3 Encoder Blocks
    - 1 Classification Block
        - \<find it and fill it up\>

- Total Weights:


### Versions
1. v1.1 - base model with no quantization
    - export type: stored in onnx format for cpu (not sure please verify)
    - datasets used:
        - IITD Spam & Ham
        - Junior Live Kaggle Spam & Ham

2. v1.2 - quantized version
    - export type:
    - datasets used:
    - IITD Spam & Ham
    - Junior Live Kaggle Spam & Ham