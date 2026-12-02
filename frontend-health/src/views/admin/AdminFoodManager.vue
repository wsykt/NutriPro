<template>
  <div class="ad-card">
    <div class="ad-head">
      <h3 class="ad-h3">食库司衡<span class="ad-h3-en">FOOD AUDIT</span></h3>
      <span class="ad-sub">共 {{ allFoods.length }} 条 · 当前显示 {{ filteredFoods.length }} 条</span>
    </div>

    <!-- 筛选栏 -->
    <div class="ad-filters">
      <select v-model="foodStatusFilter" class="ad-select">
        <option value="">全部状态</option>
        <option value="approved">已审核</option>
        <option value="pending">待审核</option>
        <option value="rejected">已拒绝</option>
      </select>
      <select v-model="foodCategoryFilter" class="ad-select">
        <option value="">全部分类</option>
        <option v-for="c in foodCategories" :key="c" :value="c">{{ c }}</option>
      </select>
      <input v-model="foodKeyword" type="text" placeholder="搜索食物名..." class="ad-input" style="flex: 1; min-width: 200px;" />
      <button class="ad-btn" @click="loadAllFoods">刷新</button>
    </div>

    <div v-if="foodLoading" class="ad-empty">加载中...</div>

    <div v-else class="ad-table-wrap" style="max-height: 560px;">
      <table class="ad-table">
        <thead>
          <tr>
            <th>名称</th>
            <th>分类</th>
            <th class="ta-r">热量</th>
            <th class="ta-r">蛋白</th>
            <th class="ta-r">脂肪</th>
            <th class="ta-r">碳水</th>
            <th class="ta-r">GI</th>
            <th class="ta-r">钙</th>
            <th class="ta-c">状态</th>
            <th class="ta-c">口径</th>
            <th class="ta-c">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="f in filteredFoods" :key="f.foodId">
            <td class="strong">{{ f.foodName }}</td>
            <td class="small">{{ f.foodCategory || '-' }}</td>
            <td class="ta-r">{{ num(f.calorie) }}</td>
            <td class="ta-r">{{ num(f.protein) }}</td>
            <td class="ta-r">{{ num(f.fat) }}</td>
            <td class="ta-r">{{ num(f.carb) }}</td>
            <td class="ta-r">{{ num(f.giValue) }}</td>
            <td class="ta-r">{{ num(f.calcium) }}</td>
            <td class="ta-c"><span :class="['ad-chip', statusClass(f.status)]">{{ statusLabel(f.status) }}</span></td>
            <td class="ta-c"><span :class="['ad-chip', basisClass(f.basisReviewStatus)]">{{ basisLabel(f.basisReviewStatus) }}</span></td>
            <td class="ta-c">
              <div class="acts">
                <button class="ad-btn sm solid" @click="openEditModal(f)">编辑</button>
                <button class="ad-btn sm" @click="openBasisModal(f)">口径审核</button>
                <button v-if="f.status !== 'approved'" class="ad-btn sm green" @click="handleApprove(f)">通过</button>
                <button v-if="f.status !== 'rejected'" class="ad-btn sm red" @click="handleReject(f)">拒绝</button>
                <button class="ad-btn sm red" @click="handleDelete(f)">删除</button>
              </div>
            </td>
          </tr>
          <tr v-if="filteredFoods.length === 0">
            <td colspan="11" class="ad-empty">暂无数据</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>

  <!-- ===================== 编辑食物 · 无遮罩气泡弹窗 ===================== -->
  <div v-if="editModal.open" class="ad-pop-wrap" @click.self="closeEditModal">
    <div class="ad-pop" style="width: 720px; max-width: 94vw;">
      <div class="ad-pop-head">
        <h3 class="ad-h3">校准食料<span class="ad-h3-en">EDIT FOOD</span></h3>
        <button class="ad-x" @click="closeEditModal">×</button>
      </div>

      <div style="max-height: 58vh; overflow-y: auto; padding-right: 4px;">
        <!-- 基本信息 -->
        <div class="ad-section">
          <p class="ad-section-tt">基本信息</p>
          <div class="ad-grid3">
            <div style="grid-column: 1 / -1;">
              <label class="ad-label">食物名称 *</label>
              <input v-model="editForm.foodName" placeholder="请输入食物名称" class="ad-input" style="width: 100%;" />
            </div>
            <div>
              <label class="ad-label">分类</label>
              <select v-model="editForm.foodCategory" class="ad-select" style="width: 100%;">
                <option value="">请选择</option>
                <option v-for="c in foodCategories" :key="c" :value="c">{{ c }}</option>
              </select>
            </div>
            <div>
              <label class="ad-label">审核状态</label>
              <select v-model="editForm.status" class="ad-select" style="width: 100%;">
                <option value="pending">待审核</option>
                <option value="approved">已审核</option>
                <option value="rejected">已拒绝</option>
              </select>
            </div>
            <div>
              <label class="ad-label">热量 (kcal/100g)</label>
              <input v-model.number="editForm.calorie" type="number" step="0.1" min="0" class="ad-input" style="width: 100%;" />
            </div>
          </div>
        </div>

        <!-- 营养成分 -->
        <div class="ad-section" style="margin-top: 12px;">
          <p class="ad-section-tt">营养成分（每 100g）</p>
          <div class="ad-grid3">
            <div>
              <label class="ad-label">蛋白质 (g)</label>
              <input v-model.number="editForm.protein" type="number" step="0.1" min="0" class="ad-input" style="width: 100%;" />
            </div>
            <div>
              <label class="ad-label">脂肪 (g)</label>
              <input v-model.number="editForm.fat" type="number" step="0.1" min="0" class="ad-input" style="width: 100%;" />
            </div>
            <div>
              <label class="ad-label">碳水化合物 (g)</label>
              <input v-model.number="editForm.carb" type="number" step="0.1" min="0" class="ad-input" style="width: 100%;" />
            </div>
            <div>
              <label class="ad-label">膳食纤维 (g)</label>
              <input v-model.number="editForm.dietFiber" type="number" step="0.1" min="0" class="ad-input" style="width: 100%;" />
            </div>
            <div>
              <label class="ad-label">GI 值</label>
              <input v-model.number="editForm.giValue" type="number" step="1" min="0" class="ad-input" style="width: 100%;" />
            </div>
            <div>
              <label class="ad-label">钙 (mg)</label>
              <input v-model.number="editForm.calcium" type="number" step="1" min="0" class="ad-input" style="width: 100%;" />
            </div>
            <div>
              <label class="ad-label">DHA (mg)</label>
              <input v-model.number="editForm.dha" type="number" step="1" min="0" class="ad-input" style="width: 100%;" />
            </div>
            <div style="grid-column: span 2;">
              <label class="ad-label">叶酸 (μg)</label>
              <input v-model.number="editForm.folicAcid" type="number" step="1" min="0" class="ad-input" style="width: 100%;" />
            </div>
          </div>
        </div>
      </div>

      <div class="ad-pop-foot">
        <div v-if="editModal.error" class="ad-err">{{ editModal.error }}</div>
        <div v-else></div>
        <div style="display: flex; gap: 10px;">
          <button class="ad-btn" @click="closeEditModal">取消</button>
          <button class="ad-btn solid" :disabled="editModal.saving" @click="saveEdit">{{ editModal.saving ? '保存中...' : '保存修改' }}</button>
        </div>
      </div>
    </div>
  </div>

  <!-- ===================== 口径审核 · 证据 + 审计 ===================== -->
  <div v-if="basisModal.open" class="ad-pop-wrap" @click.self="closeBasisModal">
    <div class="ad-pop" style="width: 860px; max-width: 96vw;">
      <div class="ad-pop-head">
        <h3 class="ad-h3">口径审核<span class="ad-h3-en">BASIS REVIEW</span></h3>
        <button class="ad-x" @click="closeBasisModal">×</button>
      </div>

      <div style="max-height: 64vh; overflow-y: auto; padding-right: 4px;">
        <div class="ad-section">
          <p class="ad-section-tt">当前记录</p>
          <div class="ad-grid3">
            <div><label class="ad-label">食物</label><div class="small">{{ basisModal.foodName }}（#{{ basisModal.foodId }}）</div></div>
            <div><label class="ad-label">当前口径状态</label><div><span :class="['ad-chip', basisClass(basisModal.basisReviewStatus)]">{{ basisLabel(basisModal.basisReviewStatus) }}</span></div></div>
            <div><label class="ad-label">来源版本</label><div class="small">{{ basisModal.sourceVersion || '未登记' }}</div></div>
            <div><label class="ad-label">生熟 / 加工</label><div class="small">{{ basisModal.foodState || 'unknown' }} / {{ basisModal.preparationMethod || '未登记' }}</div></div>
            <div><label class="ad-label">可食部 / 分母</label><div class="small">{{ basisModal.edibleBasis === true ? '是' : (basisModal.edibleBasis === false ? '否' : '未登记') }} / {{ basisModal.basisMassG ? basisModal.basisMassG + 'g' : '未登记' }}</div></div>
          </div>
        </div>

        <div class="ad-section" style="margin-top: 12px;">
          <p class="ad-section-tt">提交审核动作</p>
          <div class="ad-grid3">
            <div>
              <label class="ad-label">动作</label>
              <select v-model="basisForm.action" class="ad-select" style="width: 100%;">
                <option value="confirm">确认（pending/retracted → confirmed）</option>
                <option value="retract">撤回（confirmed → retracted）</option>
              </select>
            </div>
            <div style="grid-column: span 2;">
              <label class="ad-label">原因 *（写入审计，不可为空）</label>
              <input v-model="basisForm.reason" class="ad-input" style="width: 100%;" placeholder="例：逐值核对成分表第6版第358行后确认" />
            </div>
          </div>

          <template v-if="basisForm.action === 'confirm'">
            <div class="ad-grid3" style="margin-top: 10px;">
              <div>
                <label class="ad-label">来源版本 *</label>
                <input v-model="basisForm.sourceVersion" class="ad-input" style="width: 100%;" placeholder="中国食物成分表 第6版 2018" />
              </div>
              <div style="grid-column: span 2;">
                <label class="ad-label">可追溯定位 *</label>
                <input v-model="basisForm.locator" class="ad-input" style="width: 100%;" placeholder="表号 / 页码 / 行号（不得只写网页链接）" />
              </div>
              <div>
                <label class="ad-label">生熟状态 *</label>
                <select v-model="basisForm.foodState" class="ad-select" style="width: 100%;">
                  <option value="raw">raw（生）</option>
                  <option value="cooked">cooked（熟）</option>
                  <option value="processed">processed（加工）</option>
                </select>
              </div>
              <div>
                <label class="ad-label">加工方式 *</label>
                <input v-model="basisForm.preparationMethod" class="ad-input" style="width: 100%;" placeholder="生 / 煮 / 脱水…" />
              </div>
              <div>
                <label class="ad-label">分母 *</label>
                <select v-model="basisForm.denominator" class="ad-select" style="width: 100%;">
                  <option value="每100克可食部">每100克可食部</option>
                  <option value="每100克">每100克</option>
                </select>
              </div>
            </div>

            <p class="ad-label" style="margin-top: 12px;">数值范围 *（至少填一项；记录实际值必须落在范围内）</p>
            <div class="ad-grid3">
              <div v-for="r in basisRanges" :key="r.key">
                <label class="ad-label">{{ r.label }}（{{ r.unit }}）</label>
                <div style="display: flex; gap: 6px; align-items: center;">
                  <input v-model.number="basisForm.ranges[r.key].min" type="number" step="0.01" class="ad-input" style="width: 100%;" placeholder="min" />
                  <span>~</span>
                  <input v-model.number="basisForm.ranges[r.key].max" type="number" step="0.01" class="ad-input" style="width: 100%;" placeholder="max" />
                </div>
                <div class="small">记录值：{{ basisModal.actual[r.key] === null || basisModal.actual[r.key] === undefined ? '缺失' : basisModal.actual[r.key] }}</div>
              </div>
            </div>
          </template>

          <p v-if="basisForm.action === 'retract'" class="small" style="margin-top: 10px;">
            撤回只改口径状态，不改写已登记的生熟/加工/分母；已发布文章不会自动下架，可在文章待复核清单中查看。
          </p>
        </div>

        <div class="ad-section" style="margin-top: 12px;">
          <p class="ad-section-tt">审计记录（{{ basisModal.audits.length }} 条）</p>
          <div v-if="basisModal.audits.length === 0" class="small">暂无审计记录。</div>
          <div v-else class="ad-table-wrap" style="max-height: 220px;">
            <table class="ad-table">
              <thead>
                <tr><th>时间</th><th>动作</th><th>状态</th><th>原因</th><th>来源版本 / 定位</th><th>操作者</th></tr>
              </thead>
              <tbody>
                <tr v-for="a in basisModal.audits" :key="a.auditId">
                  <td class="small">{{ fmtTime(a.createdAt) }}</td>
                  <td class="small">{{ a.action }}</td>
                  <td class="small">{{ a.fromStatus || '-' }} → {{ a.toStatus }}</td>
                  <td class="small">{{ a.reason }}</td>
                  <td class="small">{{ a.evidenceVersion || '-' }}<br />{{ a.evidenceLocator || '-' }}</td>
                  <td class="small">{{ a.operatorName || '-' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <div class="ad-pop-foot">
        <div v-if="basisModal.error" class="ad-err">{{ basisModal.error }}</div>
        <div v-else></div>
        <div style="display: flex; gap: 10px;">
          <button class="ad-btn" @click="closeBasisModal">关闭</button>
          <button class="ad-btn solid" :disabled="basisModal.saving" @click="submitBasis">
            {{ basisModal.saving ? '提交中...' : (basisForm.action === 'confirm' ? '确认口径' : '撤回口径') }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, reactive, computed, onMounted } from 'vue'
import { api, instance } from '@/api'
import { FOOD_CATEGORIES } from '../../constants'

// ============== 食物管理 ==============
const allFoods = ref<any[]>([])
const foodLoading = ref(false)
const foodKeyword = ref('')
const foodCategoryFilter = ref('')
const foodStatusFilter = ref('')

const foodCategories = computed(() => {
  const set = new Set<string>()
  allFoods.value.forEach((f: any) => {
    if (f && f.foodCategory) set.add(f.foodCategory)
  })
  ;(FOOD_CATEGORIES as readonly string[]).forEach((c: string) => set.add(c))
  return Array.from(set).sort()
})

const filteredFoods = computed(() => {
  const kw = foodKeyword.value.trim().toLowerCase()
  return allFoods.value.filter((f: any) => {
    if (!f) return false
    const okStatus = !foodStatusFilter.value || f.status === foodStatusFilter.value
    const okCat = !foodCategoryFilter.value || f.foodCategory === foodCategoryFilter.value
    const okKw = !kw || (f.foodName && String(f.foodName).toLowerCase().indexOf(kw) >= 0)
    return okStatus && okCat && okKw
  })
})

const loadAllFoods = async () => {
  foodLoading.value = true
  try {
    const data = await api.admin.listFoods()
    allFoods.value = Array.isArray(data) ? data : []
  } catch (e) {
    console.warn('加载食物列表失败', e)
  } finally {
    foodLoading.value = false
  }
}

const statusLabel = (status: string) => {
  if (status === 'approved') return '已审核'
  if (status === 'pending') return '待审核'
  if (status === 'rejected') return '已拒绝'
  return status || '-'
}

const statusClass = (status: string) => {
  if (status === 'approved') return 'green'
  if (status === 'pending') return 'warn'
  if (status === 'rejected') return 'red'
  return ''
}

// ============== 编辑弹窗 ==============
const editModal = reactive({
  open: false,
  saving: false,
  error: '',
  foodId: null as number | null
})
const editForm = reactive<any>({
  foodName: '',
  foodCategory: '',
  status: 'pending',
  calorie: null,
  protein: null,
  fat: null,
  carb: null,
  dietFiber: null,
  giValue: null,
  calcium: null,
  dha: null,
  folicAcid: null
})

const openEditModal = (f: any) => {
  editModal.foodId = f.foodId
  editForm.foodName = f.foodName || ''
  editForm.foodCategory = f.foodCategory || ''
  editForm.status = f.status || 'pending'
  editForm.calorie = f.calorie != null ? Number(f.calorie) : null
  editForm.protein = f.protein != null ? Number(f.protein) : null
  editForm.fat = f.fat != null ? Number(f.fat) : null
  editForm.carb = f.carb != null ? Number(f.carb) : null
  editForm.dietFiber = f.dietFiber != null ? Number(f.dietFiber) : null
  editForm.giValue = f.giValue != null ? Number(f.giValue) : null
  editForm.calcium = f.calcium != null ? Number(f.calcium) : null
  editForm.dha = f.dha != null ? Number(f.dha) : null
  editForm.folicAcid = f.folicAcid != null ? Number(f.folicAcid) : null
  editModal.error = ''
  editModal.open = true
}

const closeEditModal = () => {
  editModal.open = false
  editModal.saving = false
  editModal.foodId = null
}

const saveEdit = async () => {
  if (!editForm.foodName.trim()) {
    editModal.error = '请输入食物名称'
    return
  }
  editModal.saving = true
  editModal.error = ''
  try {
    if (editModal.foodId == null) {
      throw new Error('缺少食物ID，无法保存')
    }
    await api.admin.updateFood(editModal.foodId, {
      foodName: editForm.foodName.trim(),
      foodCategory: editForm.foodCategory || '',
      status: editForm.status || 'pending',
      calorie: editForm.calorie,
      protein: editForm.protein,
      fat: editForm.fat,
      carb: editForm.carb,
      dietFiber: editForm.dietFiber,
      giValue: editForm.giValue,
      calcium: editForm.calcium,
      dha: editForm.dha,
      folicAcid: editForm.folicAcid
    })
    alert('保存成功')
    closeEditModal()
    loadAllFoods()
  } catch (e: any) {
    editModal.error = e?.response?.data?.message || e?.message || '保存失败'
  } finally {
    editModal.saving = false
  }
}

// ============== 食物审核/拒绝/删除 ==============
const handleApprove = async (f: any) => {
  if (!confirm(`确认将「${f.foodName}」审核通过？通过后将出现在用户食物库中。`)) return
  try {
    await api.admin.approveFood(f.foodId)
    alert('已审核通过')
    loadAllFoods()
  } catch (e: any) {
    alert(e?.response?.data?.message || e?.message || '操作失败')
  }
}

const handleReject = async (f: any) => {
  if (!confirm(`确认拒绝「${f.foodName}」？`)) return
  try {
    await api.admin.rejectFood(f.foodId)
    alert('已拒绝')
    loadAllFoods()
  } catch (e: any) {
    alert(e?.response?.data?.message || e?.message || '操作失败')
  }
}

const handleDelete = async (f: any) => {
  if (!confirm(`确认删除「${f.foodName}」？此操作不可恢复。`)) return
  try {
    await api.admin.deleteFood(f.foodId)
    alert('已删除')
    loadAllFoods()
  } catch (e: any) {
    alert(e?.response?.data?.message || e?.message || '操作失败')
  }
}

// ============== 口径审核（docs/355） ==============
const basisLabel = (status: string) => {
  const v = String(status || '').trim().toLowerCase()
  if (v === 'confirmed') return '已确认'
  if (v === 'retracted') return '已撤回'
  if (v === 'pending') return '待审核'
  if (v === '') return '缺失'
  return v || '缺失'
}

const basisClass = (status: string) => {
  const v = String(status || '').trim().toLowerCase()
  if (v === 'confirmed') return 'green'
  if (v === 'retracted') return 'red'
  if (v === 'pending') return 'warn'
  return ''
}

const basisRanges = [
  { key: 'calorie', label: '热量', unit: 'kcal' },
  { key: 'protein', label: '蛋白质', unit: 'g' },
  { key: 'fat', label: '脂肪', unit: 'g' },
  { key: 'carb', label: '碳水', unit: 'g' },
  { key: 'dietFiber', label: '膳食纤维', unit: 'g' },
  { key: 'calcium', label: '钙', unit: 'mg' }
] as const

const emptyRanges = () => {
  const out: Record<string, { min: number | null; max: number | null }> = {}
  basisRanges.forEach(r => { out[r.key] = { min: null, max: null } })
  return out
}

const basisModal = reactive({
  open: false,
  loading: false,
  saving: false,
  error: '',
  foodId: null as number | null,
  foodName: '',
  basisReviewStatus: '',
  sourceVersion: '',
  foodState: '',
  preparationMethod: '',
  basisMassG: null as any,
  edibleBasis: null as any,
  actual: {} as Record<string, any>,
  audits: [] as any[]
})

const basisForm = reactive({
  action: 'confirm',
  reason: '',
  expectedCurrentStatus: '',
  sourceVersion: '',
  locator: '',
  foodState: 'raw',
  preparationMethod: '',
  denominator: '每100克可食部',
  ranges: emptyRanges()
})

const resetBasisForm = (f: any) => {
  basisForm.action = f?.basisReviewStatus === 'confirmed' ? 'retract' : 'confirm'
  basisForm.reason = ''
  basisForm.expectedCurrentStatus = String(f?.basisReviewStatus ?? '')
  basisForm.sourceVersion = f?.sourceVersion || ''
  basisForm.locator = ''
  basisForm.foodState = f?.foodState && f.foodState !== 'unknown' ? f.foodState : 'raw'
  basisForm.preparationMethod = f?.preparationMethod || ''
  basisForm.denominator = '每100克可食部'
  basisForm.ranges = emptyRanges()
}

const openBasisModal = async (f: any) => {
  basisModal.foodId = f.foodId
  basisModal.foodName = f.foodName || ''
  basisModal.basisReviewStatus = f.basisReviewStatus || ''
  basisModal.sourceVersion = f.sourceVersion || ''
  basisModal.foodState = f.foodState || ''
  basisModal.preparationMethod = f.preparationMethod || ''
  basisModal.basisMassG = f.basisMassG
  basisModal.edibleBasis = f.edibleBasis
  basisModal.actual = {
    calorie: f.calorie, protein: f.protein, fat: f.fat,
    carb: f.carb, dietFiber: f.dietFiber, calcium: f.calcium
  }
  basisModal.audits = []
  basisModal.error = ''
  resetBasisForm(f)
  basisModal.open = true
  await loadBasisAudit()
}

const loadBasisAudit = async () => {
  if (basisModal.foodId == null) return
  basisModal.loading = true
  try {
    const data: any = await instance.get(`/admin/food/${basisModal.foodId}/basis-audit`)
    basisModal.audits = Array.isArray(data?.items) ? data.items : []
    if (data?.current) {
      basisModal.basisReviewStatus = data.current.basisReviewStatus || ''
      basisModal.sourceVersion = data.current.sourceVersion || ''
      basisModal.foodState = data.current.foodState || ''
      basisModal.preparationMethod = data.current.preparationMethod || ''
      basisModal.basisMassG = data.current.basisMassG
      basisModal.edibleBasis = data.current.edibleBasis
    }
  } catch (e: any) {
    basisModal.error = e?.response?.data?.message || e?.message || '加载审计记录失败'
  } finally {
    basisModal.loading = false
  }
}

const closeBasisModal = () => {
  basisModal.open = false
  basisModal.saving = false
  basisModal.error = ''
}

const submitBasis = async () => {
  if (basisModal.foodId == null) return
  const reason = basisForm.reason.trim()
  if (!reason) { basisModal.error = '请填写原因（会写入审计）'; return }
  basisModal.saving = true
  basisModal.error = ''
  try {
    const payload: any = {
      action: basisForm.action,
      reason,
      expectedCurrentStatus: basisForm.expectedCurrentStatus || undefined
    }
    if (basisForm.action === 'confirm') {
      if (!basisForm.sourceVersion.trim() || !basisForm.locator.trim() || !basisForm.preparationMethod.trim()) {
        throw new Error('确认必须填写来源版本、可追溯定位与加工方式')
      }
      const numericRange: Record<string, { min: number; max: number }> = {}
      for (const r of basisRanges) {
        const pair = basisForm.ranges[r.key]
        const hasMin = pair?.min !== null && pair?.min !== undefined && Number.isFinite(Number(pair.min))
        const hasMax = pair?.max !== null && pair?.max !== undefined && Number.isFinite(Number(pair.max))
        if (hasMin || hasMax) {
          if (!hasMin || !hasMax) throw new Error(`${r.label} 的 min/max 必须同时填写`)
          if (Number(pair.min) > Number(pair.max)) throw new Error(`${r.label} 的 min 不能大于 max`)
          numericRange[r.key] = { min: Number(pair.min), max: Number(pair.max) }
        }
      }
      if (Object.keys(numericRange).length === 0) throw new Error('至少填写一项数值范围')
      payload.evidence = {
        sourceVersion: basisForm.sourceVersion.trim(),
        locator: basisForm.locator.trim(),
        numericRange,
        basis: {
          foodState: basisForm.foodState,
          preparationMethod: basisForm.preparationMethod.trim(),
          edibleBasis: true,
          unit: 'g',
          denominator: basisForm.denominator
        }
      }
    }
    await instance.post(`/admin/food/${basisModal.foodId}/basis-review`, payload)
    alert(basisForm.action === 'confirm' ? '口径已确认' : '口径已撤回')
    closeBasisModal()
    loadAllFoods()
  } catch (e: any) {
    basisModal.error = e?.response?.data?.message || e?.message || '提交失败'
  } finally {
    basisModal.saving = false
  }
}

const fmtTime = (v: any): string => {
  if (v === null || v === undefined || v === '') return '-'
  const n = Number(v)
  if (!Number.isFinite(n)) return String(v)
  const d = new Date(n)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

// ============== 工具函数 ==============
const num = (v: any): string => {
  if (v === null || v === undefined || v === '') return '-'
  const n = Number(v)
  if (!Number.isFinite(n)) return '-'
  return String(Math.round(n * 10) / 10)
}

// ============== 初始化 ==============
onMounted(() => {
  loadAllFoods()
})
</script>
