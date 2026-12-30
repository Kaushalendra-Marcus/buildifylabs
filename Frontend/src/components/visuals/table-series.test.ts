import { describe, expect, it } from 'vitest';
import { tableSeries } from './table-series';

describe('structured visual selection', () => {
  it('orders dates with their measurements and keeps gaps', () => {
    const [series] = tableSeries({columns:['Month','Visits'],values:[
      ['2025-03','1,200'],['2025-01',0],['2025-02','—'],
    ]});
    expect(series.temporal).toBe(true);
    expect(series.values).toEqual([0,null,1200]);
  });
  it('keeps ranked measures separate and scales each cell', () => {
    const data = tableSeries({columns:['Rank','Region','Output','Costs'],values:[
      [1,'East','1.4M','$2B'],[2,'West','900K','$3.1M'],
    ]});
    expect(data.map(d => d.values)).toEqual([[1400000,900000],[2e9,3100000]]);
    expect(data[0].labels).toEqual(['East','West']);
  });
  it('requires complete shares for pie charts', () => {
    const values = [['Solar','70%'],['Wind','30%']];
    expect(tableSeries({columns:['Source type','Share'],values})[0].pie).toBe(true);
    expect(tableSeries({columns:['Source type','Growth'],values})[0].pie).toBe(false);
    expect(tableSeries({columns:['Source type','Share'],values:[...values,['Other','5%']]})[0].pie).toBe(false);
  });
  it('does not chart mixed currencies, snippets or ambiguous keys', () => {
    for (const values of [[['A','$1'],['B','₹2']],[['A','1 in 2020'],['B',2]],[['A',1],['A',2]]]) {
      expect(tableSeries({columns:['Place','Amount'], values})).toEqual([]);
    }
  });
});
