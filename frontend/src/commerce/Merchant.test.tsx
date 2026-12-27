import { act, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, it, vi } from 'vitest'
import { Merchant } from './Merchant'
import { createCommerceApi, CommerceError } from './api'
import { catalogDraft, catalogPublished } from './catalogProposalFixtures'

function inlineApi() { return {...createCommerceApi(),products:vi.fn().mockResolvedValue({items:[catalogDraft],has_more:false,next_cursor:null}),product:vi.fn().mockResolvedValue(catalogDraft),published:vi.fn().mockResolvedValue(catalogPublished)} }

it.each([
  { operation: 'update', title: '草稿保存成功', status: 'active', button: '保存草稿' },
  { operation: 'unpublish', title: '商品下架成功', status: 'active', button: '下架' },
  { operation: 'archive', title: '商品归档成功', status: 'draft', button: '归档' },
] as const)('acknowledges $operation only after its confirmed command, inside the editor', async ({ operation, title, status, button }) => {
  const original = { ...catalogPublished, status }
  const result = { ...original, version: original.version + 1, status: operation === 'unpublish' ? 'draft' as const : operation === 'archive' ? 'archived' as const : status }
  let resolve!: (value: { product: typeof result; operation: typeof operation; replayed: boolean }) => void
  const api = { ...inlineApi(), product: vi.fn().mockResolvedValue(original), mutate: vi.fn().mockReturnValue(new Promise(value => { resolve = value })) }
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  const user = userEvent.setup()
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button', { name: /管理商品/ }))
  expect(screen.queryByText(title)).not.toBeInTheDocument()
  if (operation === 'update') await user.type(screen.getByLabelText('商品名称'), '修改')
  await user.click(screen.getByRole('button', { name: button }))
  expect(screen.queryByText(title)).not.toBeInTheDocument()
  await act(async () => resolve({ product: result, operation, replayed: false }))
  const dialog = screen.getByRole('dialog', { name: '商品编辑' })
  expect(await within(dialog).findByText(title)).toBeVisible()
  if (operation === 'update') expect(within(dialog).getByText('本次修改已保存为工作草稿，尚未发布到商城。')).toBeVisible()
  expect(screen.queryByText('发布成功')).not.toBeInTheDocument()
})

it('acknowledges a replayed draft save without claiming the latest product is unpublished', async () => {
  const api = { ...inlineApi(), product: vi.fn().mockResolvedValueOnce(catalogPublished).mockResolvedValue(catalogPublished), mutate: vi.fn().mockResolvedValue({ product: catalogDraft, operation: 'update', replayed: true }) }
  const user = userEvent.setup()
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button', { name: /管理商品/ }))
  await user.type(screen.getByLabelText('商品名称'), '修改')
  await user.click(screen.getByRole('button', { name: '保存草稿' }))
  await screen.findByText('原草稿保存操作已确认')
  expect(screen.getByText('原保存草稿请求已确认，请以当前商品状态为准。')).toBeVisible()
  expect(screen.queryByText('本次修改已保存为工作草稿，尚未发布到商城。')).not.toBeInTheDocument()
})

it('acknowledges an original unpublish receipt without claiming a subsequently active product is still down', async () => {
  const receipt = { ...catalogPublished, status: 'draft' as const }
  const api = { ...inlineApi(), product: vi.fn().mockResolvedValue(catalogPublished), mutate: vi.fn().mockResolvedValue({ product: receipt, operation: 'unpublish', replayed: true }) }
  const user = userEvent.setup()
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button', { name: /管理商品/ }))
  await user.click(screen.getByRole('button', { name: '下架' }))
  await screen.findByText('原下架操作已确认')
  expect(screen.queryByText('商品下架成功')).not.toBeInTheDocument()
  expect(screen.queryByText('商品已下架，顾客暂时无法继续浏览和购买。')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '下架' })).toBeEnabled()
})

it('shows verified publication for1500ms then closes, refreshes and focuses its off-page product',async()=>{
  const api={...inlineApi(),products:vi.fn().mockResolvedValueOnce({items:[catalogDraft],has_more:false,next_cursor:null}).mockResolvedValue({items:[],has_more:false,next_cursor:null}),mutate:vi.fn().mockResolvedValue({product:catalogPublished,operation:'publish',replayed:false})}
  const user=userEvent.setup(),completed=vi.fn(),published=vi.fn()
  render(<Merchant api={api} role="catalog_manager" onPublished={published} onPublicationComplete={completed} />)
  const opener=await screen.findByRole('button',{name:/管理商品/})
  await user.click(opener)
  await user.click(await screen.findByRole('button',{name:'发布修改'}))
  await screen.findByText('发布成功')
  expect(published).toHaveBeenCalledExactlyOnceWith(catalogPublished)
  expect(completed).not.toHaveBeenCalled()
  expect(screen.getByLabelText('商品名称')).toBeDisabled()
  await act(async()=>{await new Promise(resolve=>setTimeout(resolve,1150))})
  expect(screen.getByRole('dialog',{name:'商品编辑'})).toBeVisible()
  await waitFor(()=>expect(screen.queryByRole('dialog',{name:'商品编辑'})).not.toBeInTheDocument(),{timeout:1500})
  await waitFor(()=>expect(screen.getByRole('button',{name:/管理商品/})).toHaveFocus())
  expect(api.products).toHaveBeenCalledTimes(2)
  expect(completed).toHaveBeenCalledExactlyOnceWith(catalogPublished)
})

it('cancels completed-publication closing when manually closed and another product is edited',async()=>{
  const other={...catalogDraft,product_id:'11000000-0000-4000-8000-000000000002',name:'另一件商品'}
  const api={...inlineApi(),products:vi.fn().mockResolvedValue({items:[catalogDraft,other],has_more:false,next_cursor:null}),product:vi.fn().mockImplementation(id=>Promise.resolve(id===other.product_id?other:catalogDraft)),mutate:vi.fn().mockResolvedValue({product:catalogPublished,operation:'publish',replayed:false})}
  const user=userEvent.setup(),completed=vi.fn()
  render(<Merchant api={api} role="catalog_manager" onPublicationComplete={completed} />)
  await user.click(await screen.findByRole('button',{name:/管理商品 · 合成提案耳机/}))
  await user.click(await screen.findByRole('button',{name:'发布修改'}))
  await screen.findByText('发布成功')
  await user.click(screen.getByRole('button',{name:'关闭商品编辑'}))
  await user.click(screen.getByRole('button',{name:/管理商品 · 另一件商品/}))
  await user.type(await screen.findByLabelText('商品名称'),'未保存')
  await act(async()=>{await new Promise(resolve=>setTimeout(resolve,1700))})
  expect(screen.getByRole('dialog',{name:'商品编辑'})).toBeVisible()
  expect(screen.getByLabelText('商品名称')).toHaveValue('另一件商品未保存')
  expect(completed).not.toHaveBeenCalled()
})

it('keeps the verified published product available when refreshing the list fails',async()=>{
  const api={...inlineApi(),products:vi.fn().mockResolvedValueOnce({items:[catalogDraft],has_more:false,next_cursor:null}).mockRejectedValue(new CommerceError(503)),mutate:vi.fn().mockResolvedValue({product:catalogPublished,operation:'publish',replayed:false})}
  const user=userEvent.setup()
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button',{name:/管理商品/}))
  await user.click(await screen.findByRole('button',{name:'发布修改'}))
  await screen.findByText('发布成功')
  await waitFor(()=>expect(screen.queryByRole('dialog',{name:'商品编辑'})).not.toBeInTheDocument(),{timeout:2500})
  await waitFor(()=>expect(screen.getByRole('button',{name:/管理商品/})).toHaveFocus())
  expect(screen.getByRole('alert')).toBeVisible()
})

it('does not take focus from filter input when the publication refresh finishes late',async()=>{
  let release!: (value:{items:typeof catalogPublished[];has_more:boolean;next_cursor:null})=>void
  const delayed=new Promise<{items:typeof catalogPublished[];has_more:boolean;next_cursor:null}>(resolve=>{release=resolve})
  const api={...inlineApi(),products:vi.fn().mockResolvedValueOnce({items:[catalogDraft],has_more:false,next_cursor:null}).mockReturnValue(delayed),mutate:vi.fn().mockResolvedValue({product:catalogPublished,operation:'publish',replayed:false})}
  const user=userEvent.setup()
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button',{name:/管理商品/}))
  await user.click(await screen.findByRole('button',{name:'发布修改'}))
  await screen.findByText('发布成功')
  await waitFor(()=>expect(screen.queryByRole('dialog',{name:'商品编辑'})).not.toBeInTheDocument(),{timeout:2500})
  const filter=screen.getByPlaceholderText('名称或 SKU')
  await user.type(filter,'继续筛选')
  await act(async()=>release({items:[catalogPublished],has_more:false,next_cursor:null}))
  await waitFor(()=>expect(screen.getByRole('button',{name:'刷新'})).toBeEnabled())
  expect(filter).toHaveFocus();expect(filter).toHaveValue('继续筛选')
})

it('edits specifications as a draft and publishes only the saved revision',async()=>{
  const specifications={product_type:'headphones',wearing_style:'over_ear',weight_g:260,battery_hours:40,noise_cancelling:true,use_cases:['commute'],material:'ABS',dimensions:'19 cm',source:'synthetic demo specifications'}
  const original={...catalogPublished,has_unpublished_changes:false,specifications}
  const updatedSpecs={...specifications,weight_g:240,battery_hours:50,material:'铝合金'}
  const draft={...original,version:original.version+1,draft_revision:original.draft_revision+1,has_unpublished_changes:true,specifications:updatedSpecs}
  const published={...draft,version:draft.version+1,published_revision:draft.draft_revision,has_unpublished_changes:false}
  const api={...inlineApi(),products:vi.fn().mockResolvedValue({items:[original],has_more:false,next_cursor:null}),product:vi.fn().mockResolvedValue(original),mutate:vi.fn().mockResolvedValueOnce({product:draft,operation:'update',replayed:false}).mockResolvedValueOnce({product:published,operation:'publish',replayed:false})}
  const user=userEvent.setup(),onPublished=vi.fn()
  render(<Merchant api={api} role="catalog_manager" onPublished={onPublished} />)
  await user.click(await screen.findByRole('button',{name:/管理商品/}))
  await user.clear(screen.getByLabelText('重量（克）'));await user.type(screen.getByLabelText('重量（克）'),'240')
  await user.clear(screen.getByLabelText('续航（小时）'));await user.type(screen.getByLabelText('续航（小时）'),'50')
  await user.clear(screen.getByLabelText('材质'));await user.type(screen.getByLabelText('材质'),'铝合金')
  expect(screen.getByRole('button',{name:'发布修改'})).toBeDisabled()
  await user.click(screen.getByRole('button',{name:'保存草稿'}))
  await waitFor(()=>expect(api.mutate).toHaveBeenCalledTimes(1))
  expect(api.mutate.mock.calls[0]).toEqual(['update',expect.objectContaining({specifications:updatedSpecs}),original.product_id])
  expect(onPublished).not.toHaveBeenCalled()
  await user.click(await screen.findByRole('button',{name:'发布修改'}))
  await waitFor(()=>expect(onPublished).toHaveBeenCalledWith(published))
  expect(api.mutate.mock.calls[1]).toEqual(['publish',expect.objectContaining({expected_version:draft.version}),original.product_id])
})

it('respects focus moved to the filter before the reopened editor animation frame',async()=>{
  let frame: FrameRequestCallback | undefined
  vi.spyOn(window,'requestAnimationFrame').mockImplementation(callback=>{frame=callback;return 1})
  vi.spyOn(window,'cancelAnimationFrame').mockImplementation(()=>{})
  const api=inlineApi(),user=userEvent.setup()
  render(<Merchant api={api} role="catalog_manager" />)
  const opener=await screen.findByRole('button',{name:/管理商品/})
  await user.click(opener)
  await screen.findByRole('region',{name:'商品编辑'})
  await user.click(opener)
  await user.click(opener)
  const filter=screen.getByPlaceholderText('名称或 SKU')
  await user.click(filter)
  expect(frame).toBeDefined()
  act(()=>frame?.(0))
  expect(filter).toHaveFocus()
  await user.type(filter,'筛选输入')
  expect(filter).toHaveValue('筛选输入')
})

it('opens product editing in a modal above the unchanged full-width list',async()=>{
  const api=inlineApi(),user=userEvent.setup()
  render(<Merchant api={api} role="catalog_manager" />)
  const list=screen.getByRole('region',{name:'商家商品列表'})
  const opener=await within(list).findByRole('button',{name:/管理商品/})
  expect(screen.queryByText('选择一件商品开始管理')).not.toBeInTheDocument()
  expect(screen.queryByRole('region',{name:'商品编辑'})).not.toBeInTheDocument()
  expect(api.product).not.toHaveBeenCalled()
  await user.click(opener)
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  const dialog=screen.getByRole('dialog',{name:'商品编辑'})
  expect(dialog).toContainElement(editor)
  expect(list).not.toContainElement(editor)
  expect(document.body.style.overflow).toBe('hidden')
  expect(opener).toHaveAttribute('aria-expanded','true')
  await user.click(within(dialog).getByRole('button',{name:'关闭商品编辑'}))
  expect(screen.queryByRole('region',{name:'商品编辑'})).not.toBeInTheDocument()
  expect(opener).toHaveAttribute('aria-expanded','false');expect(opener).toHaveFocus()
  expect(document.body.style.overflow).not.toBe('hidden')
})

it('preserves the same unsubmitted editor through collapse and a filter which excludes its row',async()=>{
  const api=inlineApi(),user=userEvent.setup(),confirm=vi.spyOn(window,'confirm').mockReturnValue(false)
  render(<Merchant api={api} role="catalog_manager" />)
  const opener=await screen.findByRole('button',{name:/管理商品/})
  await user.click(opener)
  const editor=await screen.findByRole('region',{name:'商品编辑'}),name=within(editor).getByLabelText('商品名称')
  await user.type(name,'未保存')
  await user.click(screen.getByRole('button',{name:'关闭商品编辑'}))
  expect(screen.queryByRole('region',{name:'商品编辑'})).not.toBeInTheDocument()
  await user.type(screen.getByPlaceholderText('名称或 SKU'),'不存在的筛选')
  await user.click(opener)
  expect(screen.getByRole('region',{name:'商品编辑'})).toBe(editor)
  expect(name).toHaveValue(catalogDraft.name+'未保存')
  expect(confirm).not.toHaveBeenCalled();expect(api.product).toHaveBeenCalledTimes(1)
  expect(screen.getByRole('dialog',{name:'商品编辑'})).toContainElement(editor)
})

it('keeps an unknown publication inline and prevents collapsing or switching away from its original request',async()=>{
  const api={...inlineApi(),mutate:vi.fn().mockRejectedValue(new CommerceError(503))},user=userEvent.setup()
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button',{name:/管理商品/}))
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  await user.click(within(editor).getByRole('button',{name:'发布修改'}))
  await within(editor).findByRole('button',{name:'重试原请求'})
  expect(screen.getByRole('button',{name:'关闭商品编辑'})).toBeDisabled()
  await user.click(screen.getByRole('button',{name:'关闭商品编辑'}))
  expect(screen.getByRole('region',{name:'商品编辑'})).toBe(editor)
  expect(api.product).toHaveBeenCalledTimes(1)
  await user.click(screen.getByRole('button',{name:'新建商品'}))
  expect(screen.getByRole('region',{name:'商品编辑'})).toBe(editor)
  expect(api.mutate).toHaveBeenCalledTimes(1)
})

it('keeps a new product modal mounted when closed and reopens it without losing input',async()=>{
  const api=inlineApi(),user=userEvent.setup()
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(screen.getByRole('button',{name:'新建商品'}))
  const editor=screen.getByRole('region',{name:'商品编辑'})
  expect(screen.getByRole('dialog',{name:'商品编辑'})).toContainElement(editor)
  await user.type(within(editor).getByLabelText('商品名称'),'未提交新商品')
  await user.click(screen.getByRole('button',{name:'关闭商品编辑'}))
  await user.click(screen.getByRole('button',{name:'新建商品'}))
  expect(screen.getByRole('region',{name:'商品编辑'})).toBe(editor)
  expect(within(editor).getByLabelText('商品名称')).toHaveValue('未提交新商品')
  expect(api.product).not.toHaveBeenCalled()
})

it('opens an explicitly requested off-page proposal product in the product modal',async()=>{
  const api={...inlineApi(),products:vi.fn().mockResolvedValue({items:[],has_more:false,next_cursor:null})}
  render(<Merchant api={api} role="catalog_manager" initialProductId={catalogDraft.product_id} initialProductRequest={1} />)
  const editor=await screen.findByRole('region',{name:'商品编辑'})
  expect(screen.getByRole('dialog',{name:'商品编辑'})).toContainElement(editor)
  expect(within(editor).getByLabelText('商品名称')).toHaveValue(catalogDraft.name)
})

it('selects the explicitly requested proposal product and reports publication only after a validated command succeeds',async()=>{
  const user=userEvent.setup(),published=vi.fn()
  const api={...createCommerceApi(),products:vi.fn().mockResolvedValue({items:[catalogDraft],has_more:false,next_cursor:null}),product:vi.fn().mockResolvedValue(catalogDraft),published:vi.fn().mockResolvedValue(catalogPublished),mutate:vi.fn().mockRejectedValueOnce(new CommerceError(503)).mockResolvedValueOnce({product:catalogPublished,operation:'publish',client_request_id:catalogDraft.product_id,replayed:false})}
  render(<Merchant api={api} role="catalog_manager" initialProductId={catalogDraft.product_id} initialProductRequest={1} onPublished={published} />)
  await screen.findByDisplayValue(catalogDraft.name)
  await user.click(screen.getByRole('button',{name:'发布修改'}))
  await screen.findByRole('alert')
  expect(published).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button',{name:'重试原请求'}))
  await waitFor(()=>expect(published).toHaveBeenCalledExactlyOnceWith(catalogPublished))
  expect(api.mutate.mock.calls[0]).toEqual(api.mutate.mock.calls[1])
})

it('retains an unknown create request for exact retry and never sends twice on success', async () => {
  const user = userEvent.setup()
  const result = { product_id: '10000000-0000-4000-8000-000000000001', sku: 'NEW-01', name: '耳机', description: '商品说明',
    price_minor: 29900, currency: 'CNY', category: 'other' as const, status: 'draft' as const, version: 1, draft_revision: 1, published_revision: null,
    has_unpublished_changes: true, created_at: '2026-09-12T01:00:00Z', updated_at: '2026-09-12T01:00:00Z', archived_at: null }
  const api = { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }),
    product: vi.fn().mockResolvedValue(result), mutate: vi.fn().mockRejectedValueOnce(new CommerceError()).mockResolvedValueOnce({ product: result, operation: 'create', client_request_id: result.product_id, replayed: true }) }
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(screen.getByRole('button', { name: '新建商品' }))
  await user.type(screen.getByLabelText('商品名称'), '耳机')
  await user.type(screen.getByLabelText('SKU'), 'NEW-01')
  await user.type(screen.getByLabelText('商品描述'), '商品说明')
  await user.clear(screen.getByLabelText('售价（最小货币单位）'))
  await user.type(screen.getByLabelText('售价（最小货币单位）'), '29900')
  await user.click(screen.getByRole('button', { name: '保存草稿' }))
  await screen.findByRole('button', { name: '重试原请求' })
  expect(screen.queryByText('草稿创建成功')).not.toBeInTheDocument()
  await user.click(await screen.findByRole('button', { name: '重试原请求' }))
  await waitFor(() => expect(api.mutate).toHaveBeenCalledTimes(2))
  expect(api.mutate.mock.calls[0]).toEqual(api.mutate.mock.calls[1])
  await waitFor(() => expect(screen.queryByRole('button', { name: '重试原请求' })).not.toBeInTheDocument())
  expect(within(screen.getByRole('dialog', { name: '商品编辑' })).getByText('原草稿创建操作已确认')).toBeVisible()
})

it('does not expose publish controls to an editor', async () => {
  const user = userEvent.setup()
  const api = { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }) }
  render(<Merchant api={api} role="catalog_editor" />)
  await user.click(screen.getByRole('button', { name: '新建商品' }))
  expect(screen.getByRole('button', { name: '保存草稿' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '发布商品' })).not.toBeInTheDocument()
})

it('locks version-conflict recovery and ignores its response after a newer selection', async () => {
  const user = userEvent.setup()
  const first = { product_id: '10000000-0000-4000-8000-000000000001', sku: 'A', name: '无线耳机', description: '说明',
    price_minor: 100, currency: 'CNY', category: 'other' as const, status: 'draft' as const, version: 1, draft_revision: 1, published_revision: null,
    has_unpublished_changes: true, created_at: '2026-09-12T01:00:00Z', updated_at: '2026-09-12T01:00:00Z', archived_at: null, images: [] }
  const second = { ...first, product_id: '10000000-0000-4000-8000-000000000002', name: '另一件商品' }
  let release!: (value: typeof first) => void
  const delayed = new Promise<typeof first>(resolve => { release = resolve })
  const api = { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [first, second], has_more: false, next_cursor: null }),
    product: vi.fn().mockResolvedValueOnce(first).mockReturnValueOnce(delayed).mockResolvedValue(second),
    mutate: vi.fn().mockRejectedValue(new CommerceError(409, 'PRODUCT_VERSION_CONFLICT')) }
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button', { name: /^管理商品 · 无线耳机/ }))
  await user.type(screen.getByLabelText('商品名称'), '修改')
  await user.click(screen.getByRole('button', { name: '保存草稿' }))
  await user.click(await screen.findByRole('button', { name: '放弃本地输入并读取最新版本' }))
  expect(screen.getByLabelText('商品名称')).toBeDisabled()
  vi.spyOn(window, 'confirm').mockReturnValue(true)
  await user.click(screen.getByRole('button', { name: /^管理商品 · 另一件商品/ }))
  await screen.findByDisplayValue('另一件商品')
  release(first)
  await waitFor(() => expect(screen.getByLabelText('商品名称')).toHaveValue('另一件商品'))
})

it('locks editing during selection, toggles the same row without discarding input and confirms switching products', async () => {
  const user = userEvent.setup()
  const first = { product_id: '10000000-0000-4000-8000-000000000001', sku: 'A', name: '商品 A', description: '说明',
    price_minor: 100, currency: 'CNY', category: 'other' as const, status: 'draft' as const, version: 1, draft_revision: 1, published_revision: null,
    has_unpublished_changes: true, created_at: '2026-09-12T01:00:00Z', updated_at: '2026-09-12T01:00:00Z', archived_at: null }
  const second = { ...first, product_id: '10000000-0000-4000-8000-000000000002', name: '商品 B' }
  let release!: (value: typeof first) => void
  const delayed = new Promise<typeof first>(resolve => { release = resolve })
  const api = { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [first, second], has_more: false, next_cursor: null }),
    product: vi.fn().mockResolvedValueOnce(first).mockReturnValueOnce(delayed).mockImplementation(id => Promise.resolve(id === first.product_id ? first : second)) }
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button', { name: /^管理商品 · 商品 A/ }))
  await screen.findByDisplayValue('商品 A')
  await user.click(screen.getByRole('button', { name: /^管理商品 · 商品 B/ }))
  expect(screen.getByLabelText('商品名称')).toBeDisabled()
  release(second)
  await screen.findByDisplayValue('商品 B')
  await user.type(screen.getByLabelText('商品名称'), '未保存')
  const editor = screen.getByRole('region', { name: '商品编辑' })
  const opener = screen.getByRole('button', { name: /^管理商品 · 商品 B/ })
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  await user.click(screen.getByRole('button',{name:'关闭商品编辑'}))
  expect(screen.queryByRole('region', { name: '商品编辑' })).not.toBeInTheDocument()
  expect(opener).toHaveAttribute('aria-expanded', 'false'); expect(opener).toHaveFocus()
  await user.keyboard('{Enter}')
  expect(screen.getByRole('region', { name: '商品编辑' })).toBe(editor)
  expect(screen.getByLabelText('商品名称')).toHaveValue('商品 B未保存')
  expect(confirm).not.toHaveBeenCalled(); expect(api.product).toHaveBeenCalledTimes(2)
  await user.click(screen.getByRole('button', { name: /^管理商品 · 商品 A/ }))
  expect(confirm).toHaveBeenCalledTimes(1)
  expect(screen.getByLabelText('商品名称')).toHaveValue('商品 B未保存')
  expect(api.product).toHaveBeenCalledTimes(2)
  confirm.mockReturnValue(true)
  await user.click(screen.getByRole('button', { name: /^管理商品 · 商品 A/ }))
  await screen.findByDisplayValue('商品 A')
  expect(confirm).toHaveBeenCalledTimes(2); expect(api.product).toHaveBeenCalledTimes(3)
})

it('resets a new draft only after accepted discard', async () => {
  const user = userEvent.setup()
  const api = { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }) }
  render(<Merchant api={api} role="catalog_editor" />)
  await user.click(screen.getByRole('button', { name: '新建商品' }))
  await user.type(screen.getByLabelText('商品名称'), '未保存草稿')
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValue(true)
  await user.click(screen.getByRole('button', { name: '新建商品' }))
  expect(screen.getByLabelText('商品名称')).toHaveValue('未保存草稿')
  await user.click(screen.getByRole('button', { name: '新建商品' }))
  expect(screen.getByLabelText('商品名称')).toHaveValue('')
  expect(confirm).toHaveBeenCalledTimes(2)
})

it('sends a selected category when creating a merchant product', async () => {
  const user = userEvent.setup()
  const api = { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [], has_more: false, next_cursor: null }),
    mutate: vi.fn().mockImplementation(() => new Promise(() => {})) }
  render(<Merchant api={api} role="catalog_editor" />)
  await user.click(screen.getByRole('button', { name: '新建商品' }))
  await user.type(screen.getByLabelText('商品名称'), '亚麻靠枕')
  await user.type(screen.getByLabelText('SKU'), 'CUSHION-01')
  await user.type(screen.getByLabelText('商品描述'), '原色亚麻')
  await user.selectOptions(screen.getByLabelText('商品品类'), 'home')
  await user.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(api.mutate).toHaveBeenCalledWith('create', expect.objectContaining({ category: 'home' }), undefined))
})

it('treats a category edit as unsaved and displays draft and published categories', async () => {
  const user = userEvent.setup()
  const draft = { product_id: '10000000-0000-4000-8000-000000000010', sku: 'CUP-01', name: '随行保温杯', description: '说明',
    price_minor: 9900, currency: 'CNY', category: 'daily' as const, status: 'active' as const, version: 2,
    draft_revision: 2, published_revision: 1, has_unpublished_changes: true, images: [],
    created_at: '2026-09-12T01:00:00Z', updated_at: '2026-09-12T01:00:00Z', archived_at: null }
  const api = { ...createCommerceApi(), products: vi.fn().mockResolvedValue({ items: [draft], has_more: false, next_cursor: null }),
    product: vi.fn().mockResolvedValue(draft), published: vi.fn().mockResolvedValue({ ...draft, category: 'home' }),
    mutate: vi.fn().mockImplementation(() => new Promise(() => {})) }
  render(<Merchant api={api} role="catalog_manager" />)
  await user.click(await screen.findByRole('button', { name: /^管理商品 · 随行保温杯/ }))
  expect(screen.getByLabelText('商品品类')).toHaveValue('daily')
  expect(await screen.findByText((_, element) => element?.classList.contains('published-price') === true && element.textContent?.includes('顾客当前品类 家居') === true)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '保存草稿' })).toBeDisabled()
  await user.selectOptions(screen.getByLabelText('商品品类'), 'digital')
  expect(screen.getByRole('button', { name: '保存草稿' })).toBeEnabled()
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
  await user.click(screen.getByRole('button', { name: '新建商品' }))
  expect(confirm).toHaveBeenCalled()
  expect(screen.getByLabelText('商品品类')).toHaveValue('digital')
  await user.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(api.mutate).toHaveBeenCalledWith('update', expect.objectContaining({ category: 'digital' }), draft.product_id))
})
