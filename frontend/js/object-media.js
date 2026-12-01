(() => {
  const allowedImagePath = /^\/api\/objects\/\d+\/image$/;

  function create(imageUrl, altText, modifierClass) {
    if (!imageUrl) {
      const emptyMedia = document.createElement('div');
      emptyMedia.style.display = 'none';
      return emptyMedia;
    }

    const media = document.createElement('div');
    media.className = `object-media ${modifierClass}`;

    const placeholder = document.createElement('span');
    placeholder.className = 'object-media-placeholder';
    placeholder.textContent = 'Загрузка изображения';
    media.append(placeholder);

    if (typeof imageUrl !== 'string' || !allowedImagePath.test(imageUrl)) {
      console.warn('Пропущена недоверенная ссылка на фото объекта.');
      placeholder.textContent = 'Изображение недоступно';
      return media;
    }

    const image = new Image();
    image.alt = altText;
    image.loading = 'lazy';
    image.decoding = 'async';
    image.referrerPolicy = 'no-referrer';
    image.addEventListener('load', () => media.classList.add('has-image'), { once: true });
    image.addEventListener('error', () => {
      media.classList.add('is-unavailable');
      placeholder.textContent = 'Фото сейчас недоступно';
      image.remove();
    }, { once: true });
    image.src = imageUrl;
    media.append(image);
    return media;
  }

  window.ObjectMedia = Object.freeze({ create });
})();