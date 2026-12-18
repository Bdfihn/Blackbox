from blackbox.stats import align_series, compute_correlation


def test_align_series_with_lag_and_correlation():
    series_a = [(f"2026-07-{d:02d}", float(d)) for d in range(1, 16)]
    series_b = [(f"2026-07-{d:02d}", float(20 - d)) for d in range(2, 17)]

    pairs = align_series(series_a, series_b, lag_days=1)
    assert len(pairs) == 15
    assert pairs[0]["day"] == "2026-07-01"
    assert pairs[0]["target_day"] == "2026-07-02"

    stats = compute_correlation(pairs)
    assert stats["n"] == 15
    assert stats["pearson_r"] == -1.0
    assert stats["pearson_p"] == 0.0
    assert "negative" in stats["verdict"]


def test_insufficient_sample_size_honest_verdict():
    pairs = align_series(
        [("2026-07-01", 1.0), ("2026-07-02", 2.0), ("2026-07-03", 3.0)],
        [("2026-07-01", 10.0), ("2026-07-02", 20.0), ("2026-07-03", 30.0)],
    )
    stats = compute_correlation(pairs)
    assert stats["n"] == 3
    assert "insufficient sample size" in stats["verdict"]
