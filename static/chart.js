function renderChart(data) {
    const container = document.getElementById('chart-container');
    container.innerHTML = '';

    const chart = LightweightCharts.createChart(container, {
        layout: {
            background: { type: 'solid', color: '#1a1a2e' },
            textColor: '#d1d5db',
        },
        grid: {
            vertLines: { color: '#2a2a4a' },
            horzLines: { color: '#2a2a4a' },
        },
        width: container.clientWidth,
        height: container.clientHeight || 450,
        timeScale: { timeVisible: true },
        crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    });

    // Candlestick
    const candleSeries = chart.addCandlestickSeries({
        upColor: '#22c55e',
        downColor: '#ef4444',
        borderDownColor: '#ef4444',
        borderUpColor: '#22c55e',
        wickDownColor: '#ef4444',
        wickUpColor: '#22c55e',
    });
    candleSeries.setData(data.candles);

    // Overlay lines (MA, BB)
    const overlayColors = ['#f59e0b', '#3b82f6', '#a855f7', '#ec4899'];
    if (data.overlays) {
        data.overlays.forEach((overlay, i) => {
            const lineSeries = chart.addLineSeries({
                color: overlayColors[i % overlayColors.length],
                lineWidth: 1,
                title: overlay.name,
            });
            lineSeries.setData(overlay.data);
        });
    }

    // Buy/Sell markers
    if (data.markers && data.markers.length > 0) {
        candleSeries.setMarkers(data.markers);
    }

    // Resize
    const observer = new ResizeObserver(() => {
        chart.applyOptions({ width: container.clientWidth });
    });
    observer.observe(container);
}
