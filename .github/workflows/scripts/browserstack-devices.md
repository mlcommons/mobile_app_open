# BrowserStack devices

The devices on our BrowserStack App Automate plan, as of 2026-12-02.
The CI workflows pick their test devices from this list.

To get the current list:

```bash
curl -s -u "$BROWSERSTACK_CREDENTIALS" https://api-cloud.browserstack.com/app-automate/devices.json
```

## Chipsets

BrowserStack does not report the chipset of a device.

Samsung sells some Galaxy S phones with an Exynos chipset in some countries and a Snapdragon chipset in others.
BrowserStack keeps both kinds under one device name and hands out either.
A leg named `samsung` can therefore run on a Snapdragon phone with the qti backend and still pass.
For these devices the Chipset column lists both.

The "Seen in device logs" column shows what the phones reported in our own runs: the model code, the chipset and how many runs.
It is filled in for devices we ran. For all other devices the chipset comes from public specs.

The CI column shows where a device is tested and with which OS version: `PR` on every pull request, `master` on master only.

## Android

| Device | OS | Chipset | Seen in device logs | CI |
|---|---|---|---|---|
| Google Pixel 6 | 12 | Google Tensor | | |
| Google Pixel 7 | 13 | Tensor G2 | | |
| Google Pixel 7 Pro | 13 | Tensor G2 | | |
| Google Pixel 8 | 14 | Tensor G3 | | |
| Google Pixel 8 Pro | 14 | Tensor G3 | | |
| Google Pixel 9 | 15, 16, 17 | Tensor G4 | | |
| Google Pixel 9 Pro | 15 | Tensor G4 | Tensor G4 (18 runs) | master (15) |
| Google Pixel 9 Pro XL | 15 | Tensor G4 | | |
| Google Pixel 10 | 16 | Tensor G5 | | |
| Google Pixel 10 Pro | 16 | Tensor G5 | Tensor G5 (6 runs) | |
| Google Pixel 10 Pro XL | 16 | Tensor G5 | | |
| Google Pixel 11 | 17 | Tensor G6 | | |
| Google Pixel 11 Pro | 17 | Tensor G6 | Tensor G6 (3 runs) | PR (17) |
| Google Pixel 11 Pro XL | 17 | Tensor G6 | | |
| Huawei Nova 11 SE | 12 | Snapdragon 680 | | |
| Motorola Moto G71 5G | 11 | Snapdragon 695 | | |
| OnePlus 11R | 13 | Snapdragon 8+ Gen 1 | | |
| OnePlus 12R | 14 | Snapdragon 8 Gen 2 | | |
| OnePlus 13R | 15 | Snapdragon 8 Gen 3 | | |
| Samsung Galaxy M32 | 11 | Dimensity 720 (MT6853) | SM-M326B, MT6853 (19 runs) | PR (11) |
| Samsung Galaxy S20 | 10 | Exynos 990 or Snapdragon 865 | not checked, the app needs Android 11 | |
| Samsung Galaxy S21 | 11, 12 | Exynos 2100 or Snapdragon 888 | SM-G991B, Exynos 2100 (5 runs) | master (12) |
| Samsung Galaxy S22 | 12 | Exynos 2200 or Snapdragon 8 Gen 1 | SM-S901B, Exynos 2200 (4 runs); SM-S901E, Snapdragon 8 Gen 1 (1 run, app crashed) | master (12) |
| Samsung Galaxy S22 Plus | 12 | Exynos 2200 or Snapdragon 8 Gen 1 | SM-S906B, Exynos 2200 (4 runs); SM-S906E, Snapdragon 8 Gen 1 (1 run, app crashed) | master (12) |
| Samsung Galaxy S22 Ultra | 12 | Exynos 2200 or Snapdragon 8 Gen 1 | SM-S908B, Exynos 2200 (4 runs); SM-S908E, Snapdragon 8 Gen 1 (1 run, app crashed) | master (12) |
| Samsung Galaxy S23 | 13 | Snapdragon 8 Gen 2 | | |
| Samsung Galaxy S23 Ultra | 13 | Snapdragon 8 Gen 2 | | |
| Samsung Galaxy S24 | 14, 16 | Exynos 2400 or Snapdragon 8 Gen 3 | SM-S921B, Exynos 2400 (23 runs); SM-S921U1, Snapdragon 8 Gen 3 (1 run) | PR (16) |
| Samsung Galaxy S24 Ultra | 14 | Snapdragon 8 Gen 3 | | |
| Samsung Galaxy S25 | 15, 17 | Snapdragon 8 Elite (SM8750) | SM-S931B (4 runs) | master (15) |
| Samsung Galaxy S25 Ultra | 15 | Snapdragon 8 Elite (SM8750) | SM-S938B (20 runs) | master (15) |
| Samsung Galaxy S26 | 16 | Exynos 2600 or Snapdragon 8 Elite Gen 5 | SM-S942B, Exynos 2600 (10 runs); SM-S942U1, Snapdragon 8 Elite Gen 5 (11 runs) | master (16) |
| Samsung Galaxy S26 Ultra | 16 | Snapdragon 8 Elite Gen 5 (SM8850) | SM-S948B (14 runs); SM-S948U1 (8 runs) | PR (16) |
| Samsung Galaxy Tab A9 Plus | 14 | Snapdragon 695 | | |
| Samsung Galaxy Tab S8 | 12 | Snapdragon 8 Gen 1 | | |
| Samsung Galaxy Tab S9 | 13 | Snapdragon 8 Gen 2 | | |
| Samsung Galaxy Tab S10 Plus | 15 | Dimensity 9300+ (MT6989) | SM-X826B (21 runs) | master (15) |
| Samsung Galaxy Tab S11 | 16 | Dimensity 9400+ (MT6991) | SM-X736B (1 run) | |
| Samsung Galaxy Tab S12 Plus | 17 | Dimensity 9500 (MT6993) | SM-X846B (2 runs) | PR (17) |

## iOS

The test package cannot start on iOS 15 or 16: the test runner needs a library those versions do not have. iOS 17 is the oldest version we can test.

| Device | OS | Chipset | CI |
|---|---|---|---|
| iPad 6th | 11 | A10 Fusion | |
| iPad 9th | 15, 18 | A13 Bionic | |
| iPad 10th | 16, 27 | A14 Bionic | |
| iPad Air 5 | 26 | M1 | |
| iPad Air 6 | 17 | M2 | |
| iPad Air 11 2026 | 26 | M4 | |
| iPad Air 13 2025 | 18, 26 | M3 | |
| iPad Pro 11 2021 | 18 | M1 | |
| iPad Pro 11 2022 | 27 | M2 | |
| iPad Pro 11 2024 | 17 | M4 | |
| iPad Pro 11 2025 | 26 | M5 | |
| iPad Pro 12.9 2020 | 14 | A12Z Bionic | |
| iPad Pro 12.9 2021 | 14, 17 | M1 | |
| iPad Pro 12.9 2022 | 16 | M2 | |
| iPad Pro 13 2024 | 17, 27 | M4 | |
| iPad Pro 13 2025 | 26 | M5 | |
| iPhone 7 | 10 | A10 Fusion | |
| iPhone 12 | 14, 17 | A14 Bionic | |
| iPhone 13 | 15, 16, 17, 18 | A15 Bionic | |
| iPhone 13 Pro Max | 18 | A15 Bionic | |
| iPhone 14 | 16, 18, 26 | A15 Bionic | |
| iPhone 14 Plus | 16 | A15 Bionic | |
| iPhone 14 Pro | 16, 26 | A16 Bionic | |
| iPhone 14 Pro Max | 16 | A16 Bionic | |
| iPhone 15 | 17, 26, 27 | A16 Bionic | |
| iPhone 15 Plus | 17 | A16 Bionic | |
| iPhone 15 Pro | 17, 27 | A17 Pro | |
| iPhone 15 Pro Max | 17, 26 | A17 Pro | |
| iPhone 16 | 18 | A18 | master (18) |
| iPhone 16 Plus | 18 | A18 | |
| iPhone 16 Pro | 18 | A18 Pro | |
| iPhone 16 Pro Max | 18, 27 | A18 Pro | |
| iPhone 16e | 18 | A18 | |
| iPhone 17 | 26 | A19 | |
| iPhone 17 Pro | 26 | A19 Pro | |
| iPhone 17 Pro Max | 26 | A19 Pro | |
| iPhone 17e | 26 | A19 | |
| iPhone 18 Pro | 27 | A20 Pro | PR (27) |
| iPhone 18 Pro Max | 27 | A20 Pro | |
| iPhone Air | 26 | A19 Pro | |
| iPhone SE 2022 | 15 | A15 Bionic | |
