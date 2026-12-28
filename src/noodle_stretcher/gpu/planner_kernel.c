/*
 * V2-frac event planning: AOT-compiled insert loop.
 *
 * Direct C transcription of the T>N branches of
 * noodle_stretcher.core.v2_frac.plan_events_frac_v2.  It is loaded through
 * ctypes (CDLL releases the GIL) and only runs on the explicit GPU path.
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
    return 1;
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
