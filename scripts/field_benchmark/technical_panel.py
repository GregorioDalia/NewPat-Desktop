"""Generate measurement-only SNP targets from the two positions of each DNP."""


def derive_snp(dnp_path, output_path):
    """Return the number of distinct usable positions written in native SNP format."""
    # Imported after the launcher selects and validates the installed NewPat source.
    from newpat_scientific.panels import SnpRecord, read_dnp_list, read_snp_list, write_snp_list

    sites = {}
    conflicts = set()
    for dnp in read_dnp_list(dnp_path):
        for index, pos in enumerate((dnp.pos1, dnp.pos2)):
            ref, alt = dnp.reference[index], dnp.alternative[index]
            if ref == alt or not 2 <= pos <= 2147483646:
                continue
            key = (dnp.chromosome, pos)
            site = SnpRecord(dnp.chromosome, pos, ref, alt)
            if key in sites and sites[key] != site:
                conflicts.add(key)
            sites[key] = site
    # An overlapping DNP can nominate different alleles at the same SNP.
    # Exclude such targets instead of choosing an allele arbitrarily.
    records = [site for key, site in sites.items() if key not in conflicts]
    if not records:
        raise ValueError("Il pannello DNP non offre siti SNP univoci. Selezionare un pannello SNP originale.")
    write_snp_list(records, output_path)  # 'x' mode protects existing input files.
    if read_snp_list(output_path) != records:
        raise ValueError("Verifica del pannello SNP tecnico fallita.")
    return len(records)
