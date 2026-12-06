/** External reference links: only built from server values, never fetched. */
import { t, type Key } from './i18n';

export function doiUrl(doi: string | null | undefined): string | null {
  if (!doi) return null;
  return 'https://doi.org/' + encodeURIComponent(doi).replace(/%2F/g, '/');
}

export function pmcUrl(pmcid: string | null | undefined): string | null {
  if (!pmcid) return null;
  return 'https://www.ncbi.nlm.nih.gov/pmc/articles/' + encodeURIComponent(pmcid) + '/';
}

export function pubmedUrl(pmid: string | null | undefined): string | null {
  if (!pmid) return null;
  return 'https://pubmed.ncbi.nlm.nih.gov/' + encodeURIComponent(pmid) + '/';
}

/** The record page for a CURIE, by prefix; an unknown prefix has none. */
export function curieUrl(curie: string): string | null {
  const [rawPrefix, ...rest] = curie.split(':');
  const id = rest.join(':');
  if (!id) return null;
  const prefix = rawPrefix.toUpperCase();
  if (prefix === 'UNIPROT') return 'https://www.uniprot.org/uniprotkb/' + encodeURIComponent(id) + '/entry';
  if (prefix === 'PDB') return 'https://www.rcsb.org/structure/' + encodeURIComponent(id);
  if (prefix === 'ALPHAFOLD') {
    const accession = id.replace(/^AF-/, '').replace(/-F\d+$/, '');
    return 'https://alphafold.ebi.ac.uk/entry/' + encodeURIComponent(accession);
  }
  if (prefix === 'ENSEMBL') return 'https://www.ensembl.org/id/' + encodeURIComponent(id);
  if (prefix === 'CHEMBL') return 'https://www.ebi.ac.uk/chembl/compound_report_card/' + encodeURIComponent(id) + '/';
  return null;
}

const tierKeys: Record<string, Key> = {
  full_text: 'tier.full_text',
  table: 'tier.table',
  supplement: 'tier.supplement',
  abstract: 'tier.abstract',
};

export function tierLabel(tier: string): string {
  const key = tierKeys[tier];
  return key ? t(key) : tier;
}
