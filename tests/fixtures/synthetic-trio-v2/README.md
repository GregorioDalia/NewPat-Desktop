# DNP and SNP caller regression on synthetic-trio-v2

The public trio uses three loci on a 300-base artificial sequence named `chr1`. Its identifier qualifies for the autosomal panel rule used by prenatal and postnatal CPI. Both callers use the same positions and read sequence design as [version 1](../synthetic-trio-v1/README.md).

The 18 expected rows are copied from the version 1 oracle with exactly one substitution in each row’s chromosome field, `chrDnpSynthetic` to `chr1`. Coordinates, alleles, sample identities, counts and genotypes are unchanged. Each maternal locus has 96 REF and 4 ALT reads, genotype 0/0. Each paternal and child locus has 50 REF and 50 ALT reads, genotype 0/1.

`inputs.sha256` pins the three BAM/BAI pairs, reference FASTA/FAI and two caller panels under [the distributed example](../../../examples/synthetic-trio/). The [example instructions](../../../examples/synthetic-trio/README.md) give the expected CPI results. The separate timing workload keeps its original sequences, files and checksums.
