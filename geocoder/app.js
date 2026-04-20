const searchForm = document.querySelector("#search-form");
const keyInput = document.querySelector("#key-input");
const cityInput = document.querySelector("#city-input");
const concurrencyInput = document.querySelector("#concurrency-input");
const retryInput = document.querySelector("#retry-input");
const delayInput = document.querySelector("#delay-input");
const addressesInput = document.querySelector("#addresses-input");
const submitButton = document.querySelector("#submit-button");
const stopButton = document.querySelector("#stop-button");
const copyFirstButton = document.querySelector("#copy-first-button");
const extractFailedButton = document.querySelector("#extract-failed-button");
const rerunFailedButton = document.querySelector("#rerun-failed-button");
const copyFailedButton = document.querySelector("#copy-failed-button");
const downloadExcelButton = document.querySelector("#download-excel-button");
const statusBox = document.querySelector("#status-box");
const progressFill = document.querySelector("#progress-fill");
const progressText = document.querySelector("#progress-text");
const totalCount = document.querySelector("#total-count");
const successCount = document.querySelector("#success-count");
const failedCount = document.querySelector("#failed-count");
const completedCount = document.querySelector("#completed-count");
const resultTableBody = document.querySelector("#result-table-body");
const failedAddressesOutput = document.querySelector("#failed-addresses-output");

const PREVIEW_LIMIT = 200;
const RENDER_BATCH_SIZE = 20;
const API_URL = "/api/geocode/amap";

let latestResults = [];
let currentJobId = 0;
let stopRequested = false;
let lastRenderedCompleted = 0;

function setStatus(type, message) {
    statusBox.className = `status-box ${type}`;
    statusBox.textContent = message;
}

function sleep(ms) {
    return new Promise((resolve) => {
        window.setTimeout(resolve, ms);
    });
}

function escapeHtml(text) {
    return String(text)
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#39;");
}

function buildMapLink(lat, lon) {
    return `https://uri.amap.com/marker?position=${lon},${lat}`;
}

function makeSafeFileName(text) {
    return text.trim().replace(/[\\/:*?"<>|]/g, "_").replace(/\s+/g, "_").slice(0, 60) || "批量地理编码结果";
}

function resetResultsView() {
    latestResults = [];
    lastRenderedCompleted = 0;
    copyFirstButton.disabled = true;
    extractFailedButton.disabled = true;
    rerunFailedButton.disabled = true;
    copyFailedButton.disabled = true;
    downloadExcelButton.disabled = true;
    failedAddressesOutput.value = "";
    resultTableBody.innerHTML = `
        <tr>
            <td colspan="7" class="empty-row">处理结果会显示在这里。</td>
        </tr>
    `;
    progressFill.style.width = "0%";
    progressText.textContent = "0 / 0";
    totalCount.textContent = "0";
    successCount.textContent = "0";
    failedCount.textContent = "0";
    completedCount.textContent = "0";
}

function setRunningState(isRunning) {
    submitButton.disabled = isRunning;
    stopButton.disabled = !isRunning;
}

function parseAddresses(rawText) {
    return rawText.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
}

function updateProgress(summary) {
    const percent = summary.total === 0 ? 0 : Math.min(100, (summary.completed / summary.total) * 100);
    progressFill.style.width = `${percent}%`;
    progressText.textContent = `${summary.completed} / ${summary.total}`;
    totalCount.textContent = String(summary.total);
    successCount.textContent = String(summary.success);
    failedCount.textContent = String(summary.failed);
    completedCount.textContent = String(summary.completed);
}

function renderPreview(results) {
    if (!results.length) {
        resultTableBody.innerHTML = `
            <tr>
                <td colspan="7" class="empty-row">还没有可展示的结果。</td>
            </tr>
        `;
        return;
    }

    resultTableBody.innerHTML = results.slice(0, PREVIEW_LIMIT).map((item) => {
        const lat = item.lat === null ? "" : Number(item.lat).toFixed(6);
        const lon = item.lon === null ? "" : Number(item.lon).toFixed(6);
        return `
            <tr>
                <td>${item.index}</td>
                <td class="left-cell">${escapeHtml(item.inputAddress)}</td>
                <td class="left-cell">${escapeHtml(item.matchedAddress || "")}</td>
                <td>${escapeHtml(lat)}</td>
                <td>${escapeHtml(lon)}</td>
                <td>${escapeHtml(item.level || "")}</td>
                <td class="${item.status === "成功" ? "success-text" : "error-text"}">${escapeHtml(item.status)}</td>
            </tr>
        `;
    }).join("");
}

async function copyText(text) {
    await navigator.clipboard.writeText(text);
}

async function geocodeOneAddress({ key, city, address, retries, delayMs }) {
    let lastError = new Error("未知错误");

    for (let attempt = 0; attempt <= retries; attempt += 1) {
        try {
            if (attempt > 0) {
                await sleep(delayMs * attempt + 300);
            }

            const response = await fetch(API_URL, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    Accept: "application/json",
                },
                body: JSON.stringify({ key, address, city }),
            });

            const data = await response.json();
            if (!response.ok) {
                throw new Error(data.error || `HTTP ${response.status}`);
            }

            return {
                matchedAddress: data.matched_address || "",
                lat: data.lat ?? null,
                lon: data.lon ?? null,
                level: data.level || "",
                adcode: data.adcode || "",
                province: data.province || "",
                city: data.city || "",
                district: data.district || "",
                status: data.success ? "成功" : "失败",
                message: data.message || "",
            };
        } catch (error) {
            lastError = error;
        }
    }

    return {
        matchedAddress: "",
        lat: null,
        lon: null,
        level: "",
        adcode: "",
        province: "",
        city: "",
        district: "",
        status: "失败",
        message: lastError.message,
    };
}

async function runBatchGeocode({ jobId, key, city, addresses, concurrency, retries, delayMs }) {
    const results = new Array(addresses.length);
    const cache = new Map();
    const summary = { total: addresses.length, completed: 0, success: 0, failed: 0 };
    let cursor = 0;

    async function worker() {
        while (true) {
            if (stopRequested || jobId !== currentJobId) {
                return;
            }

            const taskIndex = cursor;
            cursor += 1;

            if (taskIndex >= addresses.length) {
                return;
            }

            if (delayMs > 0) {
                await sleep(delayMs);
            }

            const inputAddress = addresses[taskIndex];
            const cacheKey = `${city}::${inputAddress}`;
            let geocodeResult = cache.get(cacheKey);
            if (!geocodeResult) {
                geocodeResult = await geocodeOneAddress({ key, city, address: inputAddress, retries, delayMs });
                cache.set(cacheKey, geocodeResult);
            }

            if (stopRequested || jobId !== currentJobId) {
                return;
            }

            const row = {
                index: taskIndex + 1,
                inputAddress,
                ...geocodeResult,
                mapLink: geocodeResult.lat === null ? "" : buildMapLink(geocodeResult.lat, geocodeResult.lon),
            };

            results[taskIndex] = row;
            summary.completed += 1;
            if (row.status === "成功") {
                summary.success += 1;
            } else {
                summary.failed += 1;
            }

            latestResults = results.filter(Boolean);
            updateProgress(summary);
            if (summary.completed === summary.total || summary.completed - lastRenderedCompleted >= RENDER_BATCH_SIZE) {
                renderPreview(latestResults);
                lastRenderedCompleted = summary.completed;
            }

            if (summary.completed % 50 === 0 || summary.completed === summary.total) {
                setStatus("loading", `正在处理第 ${summary.completed} / ${summary.total} 条，成功 ${summary.success} 条，失败 ${summary.failed} 条。`);
            }
        }
    }

    await Promise.all(Array.from({ length: Math.min(concurrency, addresses.length) }, () => worker()));
    return { results: results.filter(Boolean), summary };
}

function exportResultsToExcel() {
    if (!latestResults.length) {
        setStatus("error", "当前没有可导出的结果。");
        return;
    }

    if (typeof XLSX === "undefined") {
        setStatus("error", "Excel 导出组件没有加载成功，请刷新页面后重试。");
        return;
    }

    const rows = latestResults.map((item) => ({
        序号: item.index,
        原始地址: item.inputAddress,
        匹配地址: item.matchedAddress,
        纬度: item.lat,
        经度: item.lon,
        匹配级别: item.level,
        省份: item.province,
        城市: item.city,
        区县: item.district,
        区划编码: item.adcode,
        状态: item.status,
        失败原因: item.message,
        地图链接: item.mapLink,
    }));

    const worksheet = XLSX.utils.json_to_sheet(rows);
    const workbook = XLSX.utils.book_new();
    XLSX.utils.book_append_sheet(workbook, worksheet, "高德地理编码结果");
    const fileName = `${makeSafeFileName(`高德地理编码_${new Date().toISOString().slice(0, 19)}`)}.xlsx`;
    XLSX.writeFile(workbook, fileName);
    setStatus("success", `Excel 已生成并开始下载：${fileName}`);
}

function getFailedAddressesText() {
    return latestResults.filter((item) => item.status === "失败").map((item) => item.inputAddress).join("\n");
}

searchForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const key = keyInput.value.trim();
    const city = cityInput.value.trim();
    const addresses = parseAddresses(addressesInput.value);
    const concurrency = Math.max(1, Math.min(50, Number(concurrencyInput.value) || 10));
    const retries = Math.max(0, Math.min(10, Number(retryInput.value) || 0));
    const delayMs = Math.max(0, Math.min(5000, Number(delayInput.value) || 0));

    if (!key) {
        setStatus("error", "请输入你自己的高德 Key。");
        return;
    }

    if (!addresses.length) {
        setStatus("error", "请至少输入一条地址。");
        resetResultsView();
        return;
    }

    stopRequested = false;
    currentJobId += 1;
    const jobId = currentJobId;

    resetResultsView();
    updateProgress({ total: addresses.length, completed: 0, success: 0, failed: 0 });
    setRunningState(true);
    setStatus("loading", `任务已启动，共 ${addresses.length} 条地址，当前并发 ${concurrency}。`);

    try {
        const { results, summary } = await runBatchGeocode({ jobId, key, city, addresses, concurrency, retries, delayMs });
        latestResults = results;
        renderPreview(latestResults);
        copyFirstButton.disabled = !latestResults.some((item) => item.status === "成功");
        extractFailedButton.disabled = !latestResults.some((item) => item.status === "失败");
        rerunFailedButton.disabled = !latestResults.some((item) => item.status === "失败");
        downloadExcelButton.disabled = latestResults.length === 0;

        if (stopRequested || jobId !== currentJobId) {
            setStatus("error", `任务已停止。已完成 ${summary.completed} / ${summary.total} 条。`);
            return;
        }

        setStatus("success", `处理完成。共 ${summary.total} 条，成功 ${summary.success} 条，失败 ${summary.failed} 条。`);
    } catch (error) {
        setStatus("error", `批量处理失败：${error.message}`);
    } finally {
        setRunningState(false);
    }
});

stopButton.addEventListener("click", () => {
    stopRequested = true;
    currentJobId += 1;
    setRunningState(false);
    setStatus("error", "正在停止任务，已发出的请求会在返回后结束。");
});

copyFirstButton.addEventListener("click", async () => {
    const firstSuccess = latestResults.find((item) => item.status === "成功");
    if (!firstSuccess) {
        setStatus("error", "当前没有可复制的成功结果。");
        return;
    }

    try {
        await copyText(`${Number(firstSuccess.lat).toFixed(6)}, ${Number(firstSuccess.lon).toFixed(6)}`);
        setStatus("success", `已复制第一条成功结果的经纬度：${Number(firstSuccess.lat).toFixed(6)}, ${Number(firstSuccess.lon).toFixed(6)}`);
    } catch (error) {
        setStatus("error", `复制失败：${error.message}`);
    }
});

extractFailedButton.addEventListener("click", () => {
    const failedText = getFailedAddressesText();
    if (!failedText) {
        failedAddressesOutput.value = "";
        rerunFailedButton.disabled = true;
        copyFailedButton.disabled = true;
        setStatus("error", "当前没有失败地址可提取。");
        return;
    }

    failedAddressesOutput.value = failedText;
    rerunFailedButton.disabled = false;
    copyFailedButton.disabled = false;
    setStatus("success", `已提取失败地址，共 ${failedText.split("\n").length} 条。`);
});

rerunFailedButton.addEventListener("click", () => {
    const failedText = failedAddressesOutput.value.trim() || getFailedAddressesText();
    if (!failedText) {
        setStatus("error", "当前没有可重跑的失败地址。");
        return;
    }

    if (submitButton.disabled) {
        setStatus("error", "当前已有任务正在运行，请先等待完成或停止任务。");
        return;
    }

    addressesInput.value = failedText;
    failedAddressesOutput.value = failedText;
    setStatus("loading", `已回填失败地址，共 ${failedText.split("\n").length} 条，准备重新处理。`);
    searchForm.requestSubmit();
});

copyFailedButton.addEventListener("click", async () => {
    const failedText = failedAddressesOutput.value.trim();
    if (!failedText) {
        setStatus("error", "当前没有可复制的失败地址。");
        return;
    }

    try {
        await copyText(failedText);
        setStatus("success", `已复制失败地址，共 ${failedText.split("\n").length} 条。`);
    } catch (error) {
        setStatus("error", `复制失败：${error.message}`);
    }
});

downloadExcelButton.addEventListener("click", () => {
    exportResultsToExcel();
});

resetResultsView();
