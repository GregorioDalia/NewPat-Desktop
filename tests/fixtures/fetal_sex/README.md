# Fetal sex reference cases

The [upstream examples](https://github.com/lpistacchia/NEWPAT/tree/dde1a759e4b994a42ec9c9651f896394c546b109/Fetal_sex/examples) supply six calling tables in `inputs/` and eight expected native tables in `outputs/`. Run each maternal sample separately. These files are independent of the autosomal demo trio.

## Load one case

1. In a new experiment choose **Calling tables**. Use all three files with the same prefix, either `Female_fetus` or `Male_fetus`. Load `_autosomes.txt` and `_X.txt` as DNP tables and `_Y.txt` as an SNP table. Give the three tables the same maternal sample ID.
2. Select **Fetal sex → Three regional tables** and assign each file to the region in its name. Keep the 1.0 defaults and all loci. Repeat with the other prefix in a separate experiment. [Desktop instructions](../../../docs/GUI.md#select-fetal-sex-inputs)
3. Check the original tables and the desktop conclusion separately. The expected files below describe the native R calculation. A new desktop analysis also checks whether enough sites remain to interpret those ratios.

## Native engine output

Compare `Fetal_sex_summary.txt`, `Autosomal_informative_sites.txt`, `X_informative_sites.txt` and `Y_sites.txt` with the matching folder in `outputs/`. The standalone R summary takes the sample name from the autosomal input filename. A workflow can use internal aliases. Check its [sample map](../../../docs/RUNS.md#outputs-by-analysis).

| Example | Informative autosomal sites | Informative X sites | Covered Y sites | Ratio A | Ratio B | Ratio C | Native `Fetal_sex` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| Female_fetus | 16 | 6 | 0 | 1 | 0 | 0 | F |
| Male_fetus | 16 | 4 | 10 | 0.125 | 1.5 | 12 | M |

## Desktop and PDF with 1.0 defaults

Expect **Not assessable** for both cases. Each has 16 informative autosomal sites against a minimum of 30. X has 6 or 4 against a minimum of 10. The other two checks pass.

- Both cases retain 10 Y sites (`N_Y_sites_used`), including the 10 sites with zero coverage in `Female_fetus`. The table above shows **covered** sites.
- The median autosomal fetal fraction is 4% in each case, above the 0.5% DNP minimum.

The original F and M cells stay in the native files. The [desktop interpretation](../../../docs/RUNS.md#fetal-sex-records) uses the settings saved with the experiment. Keep these technical comparisons separate from validation on representative data. The upstream authors describe the classification thresholds as preliminary.
