export function normalizeSettings(value) {
    var source = value == null ? {} : value;
    if (typeof source !== 'object' || Array.isArray(source)) throw new Error('Некорректные условия Яндекса.');
    var conditions = source.conditions === undefined ? [] : source.conditions;
    var ids = source.include_ids === undefined ? [] : source.include_ids;
    var images = source.images === undefined ? {} : source.images;
    if (!Array.isArray(conditions) || !Array.isArray(ids) || !images || typeof images !== 'object' || Array.isArray(images)) throw new Error('Некорректные условия Яндекса.');
    conditions = conditions.map(function (rule) {
      if (!rule || typeof rule.field !== 'string' || !/^[A-Za-z][A-Za-z0-9_]{0,63}$/.test(rule.field) || ['eq','neq','contains','gte','lte','in'].indexOf(rule.op) < 0 || typeof rule.value !== 'string' || !rule.value.trim()) throw new Error('Заполните все условия отбора.');
      if (['gte','lte'].indexOf(rule.op) >= 0 && !/^-?\d+(?:[.,]\d+)?$/.test(rule.value.trim())) throw new Error('Для сравнения укажите число.');
      return {field:rule.field,op:rule.op,value:rule.value.trim()};
    });
    var cleanImages = Object.create(null);
    Object.keys(images).forEach(function (id) {
      var ref = images[id];
      if (!id || !ref || typeof ref.id !== 'string' || typeof ref.url !== 'string' || !/^https?:\/\//.test(ref.url)) throw new Error('Некорректный выбор изображения.');
      cleanImages[id] = {id:ref.id,url:ref.url};
    });
    if (ids.some(function (id) {return typeof id !== 'string' || !id;})) throw new Error('Некорректный выбор квартир.');
    var result = {conditions:conditions,include_ids:Array.from(new Set(ids)),images:cleanImages};
    if (new TextEncoder().encode(JSON.stringify(result)).byteLength > 1024 * 1024) throw new Error('Настройки Яндекса превышают 1 МБ.');
    return result;
  }

