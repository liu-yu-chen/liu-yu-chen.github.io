+++
title = 'Campus cat identification with LocateAnything and ResNet18'
description = 'Bounding-box-guided augmentation for recognizing seven campus cats, with an 80/20 validation study.'
category = 'Computer vision · Transfer learning'
status = 'Validation study'
weight = 3
visual = 'cats'
translationKey = 'campus-cat-identification'
+++

LocateAnything-3B finds cats in a photo. Its bounding boxes provide cropped views for training a ResNet18 classifier to identify seven registered campus cats. On the same 332 validation photos, training with these crops increased the number of correct predictions from **317 to 319**.

## From bounding boxes to training images

The localization prompt was:

```text
Locate all the instances that matches the following description: Cat.
```

![Three numbered cat bounding boxes in a campus photo](/images/campus-cat/detected-cats.jpg)

*An example of localizing several cats in one photo. The numbered boxes support separate crops and manual review.*

The dataset contained **1,647 photos**. Duplicate photos, near-duplicates and resolution variants stayed together when splitting the data into **1,315 training photos** and **332 validation photos**. The source folder supplied the cat identity label.

LocateAnything supplied a single cat box for **1,205 training photos**. Each box was expanded by about 12% on each side. Whenever the training loader read a photo with an available crop, it sampled the full frame or crop with equal probability. The remaining training photos used the full frame. Both models were evaluated on full-frame photos.

## ResNet18 architecture and training

![ResNet18 architecture from a 224-by-224 RGB photo through four residual stages to seven identity scores](/images/campus-cat/resnet18-architecture.png)

The classifier starts with ImageNet-pretrained ResNet18 weights. Each of the four residual stages contains two BasicBlocks with skip connections. Global average pooling produces a 512-dimensional vector, followed by dropout at 0.25 and a linear layer with seven outputs.

| Training phase | Parameters updated |
| --- | --- |
| Warm-up | Classification head only |
| Fine-tuning | Fourth residual stage and classification head |

Batch normalization running statistics stay fixed. A scheduler reduces the learning rate when validation loss plateaus. Early stopping monitors validation macro F1, and the selected checkpoint comes from the best validation epoch.

## Full-frame control experiment

Both runs used the same grouped 80/20 split, seed and training settings. The control run used full frames as input to the usual training augmentations. The treatment run also sampled crops from LocateAnything.

| Training input | Selected epoch | Validation accuracy | Validation macro F1 |
| --- | ---: | ---: | ---: |
| Full frame | 11 | 95.48% (317/332) | 0.9475 |
| Full frame plus LocateAnything crop augmentation | 9 | **96.08% (319/332)** | **0.9565** |

The crop-augmentation model alone recognized four photos correctly, and the full-frame model alone recognized two. The net gain was **two photos, or 0.60 percentage points**. These results describe this single validation split, which also served for model selection.

![Learning curves, validation recall, and confusion matrix for the crop-augmentation model](/images/campus-cat/crop-validation.png)

[View the full-frame control chart](/images/campus-cat/full-frame-validation.png)
