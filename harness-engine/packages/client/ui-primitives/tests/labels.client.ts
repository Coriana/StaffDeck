import type {
  DiffBlockLabels,
  JsonTreeLabels,
  MarkdownLabels,
  ReadBlockLabels,
  SearchBlockLabels,
  TerminalBlockLabels,
  WebBlockLabels,
} from '../src/index.ts'

export const markdownLabels: MarkdownLabels = {
  code: { copyLabel: 'Copy', copiedLabel: 'Copied' },
  footnotes: 'Footnotes',
}

export const diffBlockLabels: DiffBlockLabels = {
  copy: 'Copy', copied: 'Copied', collapseAria: 'Collapse diff',
  expandAria: hidden => `Expand the rest ${hidden} Line differences`,
  collapse: 'Show less', expand: hidden => `… The rest ${hidden} A`,
  files: count => `${count} ${count === 1 ? 'file' : 'files'}`,
}

export const readBlockLabels: ReadBlockLabels = {
  window: (shown, total) => `Show ${shown} / ${total} A`,
  copy: 'Copy', copied: 'Copied', collapseAria: 'Collapse content',
  expandAria: hidden => `Expand the rest ${hidden} A`,
  collapse: 'Show less', expand: hidden => `… The rest ${hidden} A`,
}

export const searchBlockLabels: SearchBlockLabels = {
  pathsSummary: (shown, total, truncated) => truncated
    ? `Show ${shown} / Total ${total} Paths`
    : `${shown} Paths`,
  matchesSummary: (shown, total, files, truncated) => truncated
    ? `Show ${shown} / Total ${total} Matching · ${files} A file`
    : `${shown} Matching · ${files} A file`,
  copy: 'Copy', copied: 'Copied', noResults: 'No results',
  collapseAria: 'Collapse results',
  expandAria: hidden => `Expand the rest ${hidden} Line Results`,
  collapse: 'Show less', expand: hidden => `… The rest ${hidden} A`,
}

export const terminalBlockLabels: TerminalBlockLabels = {
  signal: signal => `Signal ${signal}`,
  exitCode: code => `Exit Code ${code}`,
  running: 'Running', failed: 'Failed', done: 'Completed',
  copy: 'Copy', copied: 'Copied', noOutput: 'No output',
  collapseAria: 'Collapse output', collapse: 'Show less',
  expandAria: hidden => `Expand the rest ${hidden} Line Output`,
  expand: hidden => `… The rest ${hidden} A`,
}

export const jsonTreeLabels: JsonTreeLabels = {
  copyValue: 'Copy value', copyJson: 'Copy JSON', copyPath: 'Copy property path',
  copyPrettyJson: 'Copy pretty JSON', copyCompactJson: 'Copy compact JSON',
  copied: 'Copied', copyFailed: 'Copy failed',
  collapseNode: 'Collapse JSON node', expandNode: 'Expand JSON node',
  copyButtonTitle: action => `${action}; right-click for copy options`,
}

export const webBlockLabels: WebBlockLabels = {
  noResults: 'No results found', sourcesTruncated: 'Source list truncated',
  http: 'HTTP', contentTruncated: 'Content truncated', markdown: markdownLabels,
}
