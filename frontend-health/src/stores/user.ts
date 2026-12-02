import { defineStore } from 'pinia'
import {
  getToken, setToken, clearSession,
  getCurrentUserId, setCurrentUserId,
  getActAsUserId, setActAsUserId,
  getHighPerformance, setHighPerformance,
} from '@/utils/storage'
import { resetWorkoutRecords } from '@/composables/useWorkoutRecords'
import { useDietStore } from './diet'
import { useRecipeStore } from './recipe'

/**
 * 身份变化后清掉所有「按用户维度」的内存状态。
 *
 * 缓存键已经按身份分片（见 utils/storage 的 getIdentityScope），但
 * **Pinia store 的 state 和 composable 的模块级 ref 不会自己消失**。
 * 不清的话，A 登出、B 登录后，B 的界面上还挂着 A 的训练/饮食/收藏，
 * 直到对应组件重新拉数据为止 —— 这个窗口足够让人看到别人的数据。
 *
 * 只清个性化 store：article 是公开内容，清了只是白等一次请求。
 */
function resetIdentityBoundState(): void {
  resetWorkoutRecords()
  useDietStore().$reset()
  useRecipeStore().$reset()
}

export interface User {
  username: string
  avatar?: string
  token: string
  role?: string
  crowd_type?: string
  crowdType?: string
  user_id?: number
  userId?: number
  id?: number
  height?: number
  weight?: number
  age?: number
  gender?: string
  [key: string]: any
}

export const useUserStore = defineStore('user', {
  state: () => ({
    user: null as User | null,
    // 我监护的亲属列表（用于操作身份切换；relationId 供代管入口使用）
    wards: [] as Array<{ wardId: number; wardUsername: string; relationId?: number; status?: string }>,
    // 当前替谁操作：null 表示操作自己；否则是被监护人 userId
    actAsUserId: getActAsUserId(),
    // AI 处理模式：true=高性能（云端直连） false=普通模式；默认普通模式
    highPerformance: getHighPerformance()
  }),
  actions: {
    async login(username: string, password: string) {
      const { api } = await import('../api')
      try {
        const response: any = await api.auth.login({ username, password })
        if (response?.access_token || response?.token) {
          const token = response.access_token || response.token
          const uid = response.user_id || response.userId
          const user: User = {
            username: response.username || username,
            token,
            avatar: response.avatar || '',
            role: response.role || 'user',
            crowd_type: response.crowd_type || response.crowdType || '普通人',
            user_id: uid,
            height: response.height,
            weight: response.weight,
            age: response.age,
            gender: response.gender
          }
          this.user = user
          setToken(token) // 单一事实源，不再双写 user_token + token
          if (uid != null) setCurrentUserId(uid)
          // 换了账号：把上一个账号留在内存里的个性化数据清掉
          resetIdentityBoundState()
          this.setActAs(null)
          try { await this.loadWards() } catch {}
          return { success: true }
        }
        return { success: false, message: (response as any)?.message || '登录失败，请稍后重试' }
      } catch (e: any) {
        const message = e?.response?.data?.message || e?.response?.data?.error || e?.message || '登录失败，请稍后重试'
        return { success: false, message }
      }
    },
    async register(data: any) {
      const { api } = await import('../api')
      try {
        const response: any = await api.auth.register(data)
        if (response?.user_id || response?.access_token) {
          return { success: true }
        }
        return { success: false, message: (response as any)?.message || '注册失败，请稍后重试' }
      } catch (e: any) {
        const message = e?.response?.data?.message || e?.response?.data?.error || e?.message || '注册失败，请稍后重试'
        return { success: false, message }
      }
    },
    async init() {
      if (this.user?.token) return
      const token = getToken()
      if (!token) return
      try {
        const { api } = await import('../api')
        // init 阶段只查自己的资料，不做亲属切换
        const backup = getActAsUserId()
        setActAsUserId(null)
        const info: any = await api.profile.getInfo()
        if (info) {
          const uid = info.id || info.user_id || info.userId || info.user?.id
          this.user = {
            username: info.username || info.user?.username || '',
            avatar: info.avatar || info.user?.avatar || '',
            token,
            role: info.role || info.user?.role || 'user',
            crowd_type: info.crowd_type || info.crowdType || info.user?.crowd_type || '普通人',
            user_id: uid,
            height: info.height || info.user?.height,
            weight: info.weight || info.user?.weight,
            age: info.age || info.user?.age,
            gender: info.gender || info.user?.gender
          }
          if (uid != null) setCurrentUserId(uid)
          // init 完成后，恢复之前的 actAsUserId（如监护人希望直接打开替亲属操作的页面）
          if (backup != null) {
            this.actAsUserId = backup
            setActAsUserId(backup)
          }
          try { await this.loadWards() } catch {}
        }
      } catch {
        // 开发模式：后端未启动时，使用默认模拟用户，避免页面空白
        if (token === 'dev-mock-token' || localStorage.getItem('dev_mode') === 'true') {
          this.user = {
            username: '开发者',
            avatar: '',
            token,
            role: 'user',
            crowd_type: '普通人',
            user_id: 1,
            height: 170,
            weight: 65,
            age: 30,
            gender: '男'
          }
          setCurrentUserId(1)
        } else {
          this.user = null
          clearSession()
        }
      }
    },
    logout() {
      this.user = null
      this.wards = []
      this.actAsUserId = null
      clearSession()
      // clearSession 只清 token 与该身份的 localStorage 缓存；
      // 内存里的 store state 和 composable 单例要单独清
      resetIdentityBoundState()
    },
    // 头像上传成功后同步本地与 storage（移植自 health1）
    updateAvatar(url: string) {
      if (this.user) {
        this.user = { ...this.user, avatar: url }
      }
    },
    // 标记首次引导完成（移植自 health1）：写入内存 + localStorage（按 uid/username 双 key）
    setFirstLogin(value: number) {
      if (this.user) {
        this.user.first_login = value
        const uid = this.user.user_id || this.user.userId || this.user.id
        const uname = this.user.username
        if (uid != null) {
          const data = JSON.stringify({ username: uname, value })
          localStorage.setItem(`first_login_${uid}`, data)
        }
        if (uname) {
          localStorage.setItem(`first_login_user_${uname}`, String(value))
        }
      }
    },
    // 更新用户资料字段（移植自 health1，Onboarding 使用）
    updateProfile(data: Partial<User>) {
      if (this.user) {
        this.user = { ...this.user, ...data }
      }
    },
    // 载入我监护的亲属列表
    async loadWards() {
      const { api } = await import('../api')
      const list: any = await api.relation.myWards()
      const arr: Array<{ wardId: number; wardUsername: string; relationId?: number; status?: string }> =
        (Array.isArray(list) ? list : []).map((r: any) => ({
          wardId: r.wardId ?? r.ward_id,
          wardUsername: r.wardUsername ?? r.ward_username,
          // 代管入口只认 relationId：丢了它前端就不知道走哪条关系
          relationId: r.relationId ?? r.relation_id,
          status: r.status
        })).filter(x => x.wardId != null)
      this.wards = arr
    },
    async loadUserProfile() {
      const { api } = await import('../api')
      try {
        const info: any = await api.profile.getInfo()
        if (info) {
          this.user = {
            username: info.username || this.user?.username || '',
            avatar: info.avatar || info.user?.avatar || '',
            token: this.user?.token || '',
            role: info.role || 'user',
            crowd_type: info.crowdType || info.crowd_type || '普通人',
            user_id: info.userId || info.user_id || info.id || this.user?.user_id,
            height: info.height,
            weight: info.weight,
            age: info.age,
            gender: info.gender
          }
        }
      } catch (e) {
        console.warn('刷新资料失败', e)
      }
    },
    // 切换当前操作身份：传 null 代表操作自己
    setActAs(userId: number | null) {
      const changed = this.actAsUserId !== userId
      this.actAsUserId = userId
      setActAsUserId(userId)
      // 换成替亲属操作后，本人的训练/饮食/收藏不能继续留在界面上
      if (changed) resetIdentityBoundState()
    },
    // 身份代次变化后的同步：另一标签页登录/切换账号时，本页的
    // localStorage 已更新，但 Pinia state 还挂着上一个账号 —— 顶栏、
    // 代管选择与页面卡片都会显示旧身份。这里以存储为准重新拉当前资料。
    async refreshIdentity() {
      this.actAsUserId = getActAsUserId()
      const token = getToken()
      if (!token) {
        this.user = null
        this.wards = []
        this.actAsUserId = null
        resetIdentityBoundState()
        return
      }
      const storedUid = getCurrentUserId()
      const currentUid = this.user?.user_id ?? this.user?.userId ?? this.user?.id
      if (storedUid != null && currentUid != null
          && Number(storedUid) === Number(currentUid)) {
        // 同一账号只切换了代管对象：选择已同步，不需要重拉资料
        return
      }
      // 账号确实换了：先清掉上一个账号留在内存里的个性化卡片数据
      if (currentUid != null) resetIdentityBoundState()
      try {
        const { api } = await import('../api')
        const info: any = await api.profile.getInfo()
        if (!info) {
          this.user = null
          this.wards = []
          return
        }
        const uid = info.id || info.user_id || info.userId || info.user?.id
        this.user = {
          username: info.username || info.user?.username || '',
          avatar: info.avatar || info.user?.avatar || '',
          token,
          role: info.role || info.user?.role || 'user',
          crowd_type: info.crowd_type || info.crowdType || info.user?.crowd_type || '普通人',
          user_id: uid,
          height: info.height || info.user?.height,
          weight: info.weight || info.user?.weight,
          age: info.age || info.user?.age,
          gender: info.gender || info.user?.gender
        }
        if (uid != null) setCurrentUserId(uid)
        try { await this.loadWards() } catch { this.wards = [] }
      } catch {
        // 新身份不可用时不保留旧账号名字，避免顶栏继续显示上一个账号
        this.user = null
        this.wards = []
        resetIdentityBoundState()
      }
    },
    // 切换 AI 处理模式：true=高性能（云端直连），false=普通模式（默认）
    setHighPerformance(enabled: boolean) {
      this.highPerformance = enabled
      setHighPerformance(enabled)
    }
  },
  getters: {
    isLogin: (state) => !!state.user,
    isLoggedIn: (state) => !!state.user,
    isAdmin: (state) => !!state.user && state.user.role === 'admin',
    avatar: (state): string => state.user?.avatar || '',
    // 当前操作对象的 userId
    activeUserId: (state): number | null => {
      if (!state.user) return null
      if (state.actAsUserId != null) return state.actAsUserId
      const id = state.user.user_id || state.user.userId || state.user.id
      return typeof id === 'number' ? id : id != null ? parseInt(String(id), 10) : null
    },
    // 当前代管对象对应的关系 ID；不在代管态或关系未加载时为 null。
    // 代管入口（饮食代录/周报）必须带它，不能用 wardId 自行拼关系。
    actAsRelationId: (state): number | null => {
      if (state.actAsUserId == null) return null
      const w = state.wards.find(x => x.wardId === state.actAsUserId)
      return w?.relationId ?? null
    },
    // 当前操作对象的显示名
    activeUserLabel: (state): string => {
      if (!state.user) return '未登录'
      if (state.actAsUserId != null) {
        const w = state.wards.find(x => x.wardId === state.actAsUserId)
        if (w) return `替 ${w.wardUsername} 操作`
        return `替 #${state.actAsUserId} 操作`
      }
      return state.user.username || '自己'
    }
  }
})