import {test} from 'node:test'
import assert from 'node:assert/strict'
import * as model from '../src/chartModel.ts'
import * as api from '../src/api.ts'

test('all six periods reserve 120 market slots even with a short month history',()=>{
  for (const [prefix,n,h] of [[100,12,5],[465,24,10],[500,90,39],[500,180,72],[500,336,72],[500,288,72]]){
    const end=prefix+n-1
    const view=model.marketRange(end)
    assert.equal(end-view.from+1,120)
    assert.equal(view.to-end,51)
    assert.ok(Math.abs((end-view.from+.5)/(view.to-view.from+1)-.70)<.005)
    if(n===12) assert.equal(view.from,-8)
    const full=model.fullRange(prefix,end,end+h)
    assert.ok(full.from<=Math.min(prefix,view.from))
    assert.ok(full.to>end+h)
  }
})

test('the comparison stroke is neutral and faint',()=>{
  assert.equal(model.comparisonStroke,'rgba(166,166,166,0.15)')
})

test('only displayed prices use integer rounding',()=>{
  assert.equal(api.priceText(48123.5),'48,124')
  assert.equal(api.priceText(48123.49),'48,123')
  assert.equal(api.priceText(0),'0')
  assert.equal(api.priceText(undefined),'—')
  assert.equal(api.fmt(12.345),'12.35')
  assert.equal(api.pct(1.23),'+1.23%')
})
