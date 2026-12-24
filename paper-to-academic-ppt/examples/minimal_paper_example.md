# Lightweight Graph-Regularized Sensor Calibration

> 说明：本文件为**合成最小示例（非正式测试案例）**，仅用于演示 `paper-to-academic-ppt` 的输入格式、证据抽取与调用链路。

Authors: Demo Author A, Demo Author B
Year: 2025

## Abstract
Low-cost air quality sensors drift significantly under humidity swings.
We present a graph-regularized calibration method (GRC) that leverages spatial consistency across nearby stations.
On a synthetic 12-node benchmark, GRC achieves R² = 0.94 and cuts MAE from 8.6 μg/m³ to 4.1 μg/m³.

## 1. Introduction
Existing per-sensor linear calibration models ignore co-located spatial dynamics and drift rapidly after 30 days.
Deploying frequent reference recalibration is expensive for urban monitoring networks.
A lightweight method preserving calibration accuracy without dense reference stations is needed.

## 2. Method
GRC constructs a time-varying neighborhood graph among nearby sensors and minimizes a coupled Huber-Laplacian loss.
Fig. 1: Overview schematic of the GRC calibration pipeline showing graph construction and residual correction.
Equation (1): L = L_huber + 0.15 * L_laplacian controls smoothness across neighboring nodes.

## 3. Results
Across 30-day drift tests, GRC lowers MAE to 4.1 μg/m³ (±0.3 μg/m³) compared with 8.6 μg/m³ for linear regression (p < 0.001).
Table 1: Benchmark comparison reporting R² = 0.94, MAE 4.1 μg/m³, and inference time 2.4 ms per window.
Fig. 2: Experimental MAE error curve over 30 days showing error bars (±0.3 μg/m³) under variable humidity.

## 4. Limitations
All tests rely on simulated coastal humidity ranges; arid and sub-zero environments were not evaluated.
Sensor dropout rates above 25% can degrade neighborhood graph reliability.

## 5. Conclusion
GRC improves low-cost sensor stability across the tested drift benchmarks (Table 1, Fig. 2), while humidity and dropout bounds are explicitly scoped in Section 4.
