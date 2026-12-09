/** Node 20 没有 EventSource,部分模块加载时会引用它。测试里不使用事件流,放一个空实现即可。 */
if (typeof globalThis.EventSource === 'undefined') {
  class EventSourceStub {
    addEventListener() {}
    removeEventListener() {}
    close() {}
  }
  Object.assign(globalThis, { EventSource: EventSourceStub })
}
