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
#include <stdlib.h>

#ifdef _WIN32
#define PLANNER_EXPORT __declspec(dllexport)
#else
#define PLANNER_EXPORT __attribute__((visibility("default")))
#endif

#pragma STDC FP_CONTRACT OFF

PLANNER_EXPORT int32_t planner_abi_version(void)
{
    return 3;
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

/*
 * T<N delete source-time mapping builder.  Mirrors
 * v2_frac._build_delete_mapping (float32 q + fade metadata).
 *
 * Spans are the skipped period intervals [anchors[i], ends[i]) plus the
 * non-empty gap intervals [gap_delete_start[g], +gap_delete_len[g]).  They
 * are sorted by start (ties keep reference order: skipped periods first,
 * then gaps), merged, and the kept segments fill q_out[0..T-1].  Removed
 * positions stay NaN.  fade_n0/fade_f/fade_delta/fade_next receive the
 * same fields as the Python fade tuples; only entries with F>=2 are kept.
 *
 * q is filled with exactly the two float32 roundings of the reference:
 *   q[n] = (float)( (float)n - (float)o0 ) + (float)s0
 * (np.subtract followed by np.add on a float32 array).  The kernel is
 * compiled with -ffp-contract=off -fno-fast-math so both roundings remain.
 * Fade F uses nearbyint(del_len / 4.0), i.e. Python's round-half-even on
 * the same double quotient.  Outputs are float32 for delta/next just like
 * the GPU renderer's conversion of the Python reference tuples.
 */
typedef struct {
    double z;
    double e;
    int64_t order;
} delete_span;

static int delete_span_cmp(const void *pa, const void *pb)
{
    const delete_span *a = (const delete_span *)pa;
    const delete_span *b = (const delete_span *)pb;
    if (a->z < b->z) {
        return -1;
    }
    if (a->z > b->z) {
        return 1;
    }
    if (a->order < b->order) {
        return -1;
    }
    if (a->order > b->order) {
        return 1;
    }
    return 0;
}

static double delete_fill_kept(float *q_out, int64_t T,
                               double o0, double s0, double length)
{
    const double o1 = o0 + length;
    const int64_t n0 = (o0 >= (double)T) ? T : (int64_t)ceil(o0);
    const int64_t n1 = (o1 >= (double)T) ? T : (int64_t)ceil(o1);
    if (n1 > n0) {
        const float of = (float)o0;
        const float sf = (float)s0;
        for (int64_t n = n0; n < n1; ++n) {
            const float nf = (float)n;
            const float d = nf - of;
            q_out[n] = d + sf;
        }
    }
    return o1;
}

PLANNER_EXPORT int32_t build_delete_mapping_f32(
    int64_t N, int64_t T, int64_t m, int64_t ng, int32_t fade_enabled,
    const double *anchors, const double *ends, const uint8_t *skip,
    const int64_t *gap_delete_start, const int64_t *gap_delete_len,
    float *q_out,
    int64_t *fade_n0_out, int64_t *fade_f_out,
    float *fade_delta_out, float *fade_next_out,
    int64_t *fade_count_out)
{
    if (N <= 0 || T <= 0 || T >= N || m < 0 || ng < 0) {
        return 1;
    }
    if (m > INT64_MAX - ng) {
        return 2;
    }
    const int64_t cap = m + ng;
    if (q_out == NULL || fade_count_out == NULL) {
        return 3;
    }
    if (cap > 0 && (fade_n0_out == NULL || fade_f_out == NULL
                    || fade_delta_out == NULL || fade_next_out == NULL)) {
        return 3;
    }
    if (m > 0 && (anchors == NULL || ends == NULL || skip == NULL)) {
        return 4;
    }
    if (ng > 0 && (gap_delete_start == NULL || gap_delete_len == NULL)) {
        return 5;
    }

    delete_span *spans = NULL;
    if (cap > 0) {
        if ((uint64_t)cap > SIZE_MAX / sizeof(delete_span)) {
            return 2;
        }
        spans = (delete_span *)malloc((size_t)cap * sizeof(delete_span));
        if (spans == NULL) {
            return 7;
        }
    }

    int32_t rc = 0;
    int64_t count = 0;
    int64_t order = 0;
    for (int64_t i = 0; i < m; ++i) {
        if (!skip[i]) {
            continue;
        }
        const double z = anchors[i];
        const double e = ends[i];
        if (!isfinite(z) || !isfinite(e)) {
            rc = 8;
            goto done;
        }
        spans[count].z = z;
        spans[count].e = e;
        spans[count].order = order++;
        ++count;
    }
    for (int64_t g = 0; g < ng; ++g) {
        const int64_t ln = gap_delete_len[g];
        if (ln <= 0) {
            continue;
        }
        const int64_t st = gap_delete_start[g];
        if (st > INT64_MAX - ln) {
            rc = 8;
            goto done;
        }
        spans[count].z = (double)st;
        spans[count].e = (double)(st + ln);
        spans[count].order = order++;
        ++count;
    }
    if (count > 1) {
        qsort(spans, (size_t)count, sizeof(delete_span), delete_span_cmp);
    }

    /* Merge in place; identical ordering to the Python loop. */
    int64_t merged_count = 0;
    for (int64_t i = 0; i < count; ++i) {
        const double z = spans[i].z;
        const double e = spans[i].e;
        if (e <= z) {
            continue;
        }
        if (merged_count > 0 && z <= spans[merged_count - 1].e) {
            if (e > spans[merged_count - 1].e) {
                spans[merged_count - 1].e = e;
            }
        } else {
            spans[merged_count].z = z;
            spans[merged_count].e = e;
            ++merged_count;
        }
    }

    const float nan_f = (float)NAN;
    for (int64_t n = 0; n < T; ++n) {
        q_out[n] = nan_f;
    }

    double out_pos = 0.0;
    double src_pos = 0.0;
    int64_t fade_count = 0;
    for (int64_t idx = 0; idx < merged_count; ++idx) {
        const double z = spans[idx].z;
        const double e = spans[idx].e;
        if (z > src_pos) {
            out_pos = delete_fill_kept(q_out, T, out_pos, src_pos,
                                       z - src_pos);
        }
        const double del_len = e - z;
        if (fade_enabled && e < (double)N) {
            const double fv = nearbyint(del_len / 4.0);
            if (!isfinite(fv)) {
                rc = 9;
                goto done;
            }
            int64_t F = (int64_t)fv;
            if (F < 1) {
                F = 1;
            }
            if (F >= 2) {
                if (fade_count >= cap) {
                    rc = 9;
                    goto done;
                }
                const double next_bound = (idx + 1 < merged_count)
                    ? spans[idx + 1].z : (double)N;
                fade_n0_out[fade_count] = (int64_t)ceil(out_pos);
                fade_f_out[fade_count] = F;
                fade_delta_out[fade_count] = (float)(-del_len);
                fade_next_out[fade_count] = (float)next_bound;
                ++fade_count;
            }
        }
        src_pos = e;
    }
    if (src_pos < (double)N) {
        out_pos = delete_fill_kept(q_out, T, out_pos, src_pos,
                                   (double)N - src_pos);
    }
    fade_count_out[0] = fade_count;

done:
    free(spans);
    return rc;
}
