/*
 * V2-frac event planning: AOT-compiled insert and delete loops.
 *
 * Direct C transcriptions of the T>N and T<N branches of
 * noodle_stretcher.core.v2_frac.plan_events_frac_v2.  They are loaded through
 * ctypes (CDLL releases the GIL) and only run on the explicit GPU path.
 * Build with floating-point contraction and fast-math disabled so each
 * double operation rounds in the same order as the Python reference.
 */
#include <stdint.h>
#include <math.h>
#include <string.h>
#include <limits.h>

#ifdef _WIN32
#define PLANNER_EXPORT __declspec(dllexport)
#else
#define PLANNER_EXPORT __attribute__((visibility("default")))
#endif

#pragma STDC FP_CONTRACT OFF

PLANNER_EXPORT int32_t planner_abi_version(void)
{
    return 2;
}

PLANNER_EXPORT int32_t plan_insert_f64(
    int64_t N, int64_t T, int64_t m, int64_t ng,
    const double *anchors, const double *periods, const double *dither,
    const int64_t *gap_starts, const int64_t *gap_ends,
    int32_t *counts_out, int64_t *gap_zero_out,
    double *inserted_out, double *extra_out,
    int32_t rule_zero_sign, int32_t has_dither)
{
    if (N <= 0 || T <= 0 || m < 0 || ng < 0) {
        return 1;
    }
    if (m > 0 && (anchors == NULL || periods == NULL || counts_out == NULL)) {
        return 2;
    }
    if (ng > 0 && (gap_starts == NULL || gap_ends == NULL
                   || gap_zero_out == NULL)) {
        return 3;
    }
    if (inserted_out == NULL || extra_out == NULL) {
        return 4;
    }
    if (m > 0 && (!rule_zero_sign || has_dither) && dither == NULL) {
        return 5;
    }
    if (ng > 0) {
        memset(gap_zero_out, 0, (size_t)ng * sizeof(int64_t));
    }
    if (m > 0) {
        memset(counts_out, 0, (size_t)m * sizeof(int32_t));
    }

    const double T_over_N = (double)T / (double)N;
    const double td_over_N = (double)(T - N) / (double)N;
    double extra = 0.0;
    double inserted = 0.0;
    int64_t gi = 0;

    if (!rule_zero_sign && !has_dither) {
        for (int64_t i = 0; i < m; ++i) {
            const double a = anchors[i];
            while (gi < ng && (double)gap_starts[gi] < a) {
                const double e_gap = (double)gap_ends[gi];
                const double err_end = td_over_N * e_gap - extra;
                if (err_end > 0.0) {
                    const double c = ceil(err_end);
                    if (!(c >= 1.0) || c > 9.0e18) {
                        return 6;
                    }
                    const int64_t zc = (int64_t)c;
                    gap_zero_out[gi] = zc;
                    extra += (double)zc;
                }
                ++gi;
            }
            const double base = (T_over_N * a) - a;
            const double p = periods[i];
            double err = base - extra;
            if (2.0 * err > p) {
                int64_t k = 1;
                extra += p;
                inserted += p;
                err -= p;
                while (2.0 * err > p) {
                    ++k;
                    extra += p;
                    inserted += p;
                    err -= p;
                }
                if (k > INT_MAX) {
                    return 7;
                }
                counts_out[i] = (int32_t)k;
            }
        }
    } else {
        for (int64_t i = 0; i < m; ++i) {
            const double a = anchors[i];
            while (gi < ng && (double)gap_starts[gi] < a) {
                const double e_gap = (double)gap_ends[gi];
                const double err_end = td_over_N * e_gap - extra;
                if (err_end > 0.0) {
                    const double c = ceil(err_end);
                    if (!(c >= 1.0) || c > 9.0e18) {
                        return 6;
                    }
                    const int64_t zc = (int64_t)c;
                    gap_zero_out[gi] = zc;
                    extra += (double)zc;
                }
                ++gi;
            }
            const double base = (T_over_N * a) - a;
            const double p = periods[i];
            double err = base - extra + dither[i];
            int64_t k = 0;
            if (rule_zero_sign) {
                while (err > 0.0) {
                    ++k;
                    extra += p;
                    inserted += p;
                    err -= p;
                }
            } else {
                while (2.0 * err > p) {
                    ++k;
                    extra += p;
                    inserted += p;
                    err -= p;
                }
            }
            if (k > INT_MAX) {
                return 7;
            }
            counts_out[i] = (int32_t)k;
        }
    }

    while (gi < ng) {
        const double e_gap = (double)gap_ends[gi];
        const double err_end = td_over_N * e_gap - extra;
        if (err_end > 0.0) {
            const double c = ceil(err_end);
            if (!(c >= 1.0) || c > 9.0e18) {
                return 6;
            }
            const int64_t zc = (int64_t)c;
            gap_zero_out[gi] = zc;
            extra += (double)zc;
        }
        ++gi;
    }

    inserted_out[0] = inserted;
    extra_out[0] = extra;
    return 0;
}

/*
 * T<N delete planner.  Mirrors the delete branch of
 * plan_events_frac_v2: anchors are consumed left to right; a deleted period
 * consumes two anchors (the skipped anchor plus the next one), and long quiet
 * gaps remove integer zero samples from the end of the gap.
 *
 * Outputs:
 *   gap_delete_start_out[ng], gap_delete_len_out[ng]  (start initialized -1)
 *   skip_out[m]                                       (uint8 0/1)
 *   skip_count_out, removed_total_out
 * Python computes ``removed`` with np.sum(periods[skip]) exactly as the
 * reference does, so only skip flags and gap arrays are returned here.
 */
PLANNER_EXPORT int32_t plan_delete_f64(
    int64_t N, int64_t T, int64_t m, int64_t ng,
    const double *anchors, const double *periods, const double *dither,
    const int64_t *gap_starts, const int64_t *gap_ends,
    int64_t *gap_delete_start_out, int64_t *gap_delete_len_out,
    uint8_t *skip_out, int64_t *skip_count_out, double *removed_total_out,
    int32_t rule_zero_sign)
{
    if (N <= 0 || T <= 0 || T >= N || m < 0 || ng < 0) {
        return 1;
    }
    if (m > 0 && (anchors == NULL || periods == NULL || dither == NULL
                  || skip_out == NULL)) {
        return 2;
    }
    if (ng > 0 && (gap_starts == NULL || gap_ends == NULL
                   || gap_delete_start_out == NULL
                   || gap_delete_len_out == NULL)) {
        return 3;
    }
    if (skip_count_out == NULL || removed_total_out == NULL) {
        return 4;
    }

    for (int64_t g = 0; g < ng; ++g) {
        gap_delete_start_out[g] = -1;
        gap_delete_len_out[g] = 0;
    }
    if (m > 0) {
        memset(skip_out, 0, (size_t)m * sizeof(uint8_t));
    }

    const double td_over_N = (double)(T - N) / (double)N;
    double removed_total = 0.0;
    int64_t skip_count = 0;
    int64_t i = 0;
    int64_t gi = 0;

    while (i < m) {
        const double a = anchors[i];
        const double p = periods[i];
        const double d = dither[i];
        while (gi < ng && (double)gap_starts[gi] < a) {
            const double e_gap = (double)gap_ends[gi];
            const double err_end = td_over_N * e_gap + removed_total;
            if (err_end < 0.0) {
                const double c = floor(-err_end + 0.5);
                if (!isfinite(c)) {
                    return 8;
                }
                if (c > 0.0) {
                    const int64_t gap_len =
                        gap_ends[gi] - gap_starts[gi];
                    int64_t dlen;
                    if (c >= (double)gap_len) {
                        dlen = gap_len;
                    } else {
                        dlen = (int64_t)c;
                    }
                    if (dlen > 0) {
                        gap_delete_start_out[gi] =
                            gap_ends[gi] - dlen;
                        gap_delete_len_out[gi] = dlen;
                        removed_total += (double)dlen;
                    }
                }
            }
            ++gi;
        }
        const double base = td_over_N * a;
        const double err = base + removed_total + d;
        const int skip_now = rule_zero_sign ? (err < 0.0)
                                            : (2.0 * err < -p);
        if (skip_now) {
            skip_out[i] = 1;
            ++skip_count;
            removed_total += p;
            i += 2;
        } else {
            ++i;
        }
    }

    while (gi < ng) {
        const double e_gap = (double)gap_ends[gi];
        const double err_end = td_over_N * e_gap + removed_total;
        if (err_end < 0.0) {
            const double c = floor(-err_end + 0.5);
            if (!isfinite(c)) {
                return 8;
            }
            if (c > 0.0) {
                const int64_t gap_len = gap_ends[gi] - gap_starts[gi];
                int64_t dlen;
                if (c >= (double)gap_len) {
                    dlen = gap_len;
                } else {
                    dlen = (int64_t)c;
                }
                if (dlen > 0) {
                    gap_delete_start_out[gi] = gap_ends[gi] - dlen;
                    gap_delete_len_out[gi] = dlen;
                    removed_total += (double)dlen;
                }
            }
        }
        ++gi;
    }

    skip_count_out[0] = skip_count;
    removed_total_out[0] = removed_total;
    return 0;
}
