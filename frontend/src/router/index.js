import { createRouter, createWebHashHistory } from 'vue-router';
import Explore from '../Explore.vue';
import Home from '../Home.vue';
import UpdateLog from '../UpdateLog.vue';

// 阅读器覆盖层背后的舞台路由：StoryReader 由 App.vue 按路由参数挂载，
// 不在这里渲染任何页面内容；关闭/后退后回到原来的 Explore / Compare 页面。
const StoryStage = {
  name: 'StoryStage',
  render: () => null,
};

const routes = [
  {
    path: '/',
    name: 'Explore',
    component: Explore,
  },
  {
    path: '/compare',
    name: 'Compare',
    component: Home,
  },
  {
    path: '/log',
    name: 'UpdateLog',
    component: UpdateLog,
  },
  {
    // 兼容 #story/<qid>[/<beat>[/<release>]] 与 vue-router 规范化出的 #/story/...；
    // 具体参数由 App.vue 用 storyBridge.parseStoryHash 严格校验。
    path: '/story/:storyPath(.*)*',
    name: 'Story',
    component: StoryStage,
  },
  {
    path: '/:pathMatch(.*)*',
    redirect: '/',
  },
];

const router = createRouter({
  history: createWebHashHistory(),
  routes,
  scrollBehavior(to, from, savedPosition) {
    // 前进/后退恢复原页面滚动位置（例如从阅读器返回搜索结果或 Explore）
    if (savedPosition) return savedPosition;
    // 打开阅读器时不滚动底层舞台，关闭后由返回目标决定
    if (to.name === 'Story') return false;
    return { top: 0 };
  },
});

export default router;
