-- 001_init.sql — таблицы приложения Documentation Editor.
--
-- Создаются один раз; повторное выполнение скрипта безопасно
-- (CREATE TABLE IF NOT EXISTS). Существующие таблицы программ
-- `programs_type` и `programs_changes` скрипт не изменяет.
--
-- Все новые таблицы — InnoDB с кодировкой utf8mb4. Связи с таблицами
-- программ (MyISAM, cp1251) логические: внешних ключей между таблицами
-- разных движков быть не может.
--
-- Выполняется: tools/db_init.py, либо администратором базы вручную.

-- ----------------------------------------------------------------------
-- documentation — статьи документации.
-- Столбцы таблицы модуля Documentation сохранены; добавлены ProgramID,
-- Kind и источник GitHub. У общих статей ProgramID = 0.
-- Уникальность Slug действует внутри программы и вида документации.
-- ----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `documentation` (
  `ID` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `ProgramID` INT UNSIGNED NOT NULL DEFAULT 0,
  `Kind` ENUM('user','tech') NOT NULL DEFAULT 'user',
  `Section` VARCHAR(100) NOT NULL DEFAULT 'Общее',
  `Title` VARCHAR(255) NOT NULL,
  `Slug` VARCHAR(150) NOT NULL,
  `Content` MEDIUMTEXT,
  `SortOrder` INT NOT NULL DEFAULT 0,
  `CreatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `UpdatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  `CreatedBy` VARCHAR(255),
  `UpdatedBy` VARCHAR(255),
  `SourceRepo` VARCHAR(200) NULL,
  `SourcePath` VARCHAR(500) NULL,
  `SourceSha` CHAR(40) NULL,
  `SourceSyncedAt` DATETIME NULL,
  PRIMARY KEY (`ID`),
  UNIQUE KEY `uq_doc_slug` (`ProgramID`, `Kind`, `Slug`),
  KEY `idx_doc_section` (`Section`),
  KEY `idx_doc_order` (`SortOrder`),
  KEY `idx_doc_program` (`ProgramID`, `Kind`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ----------------------------------------------------------------------
-- documentation_image — изображения статей. Совпадает с модулем.
-- ----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `documentation_image` (
  `ID` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `DocID` INT UNSIGNED NOT NULL,
  `Placeholder` VARCHAR(100) NOT NULL,
  `MimeType` VARCHAR(50) DEFAULT 'image/png',
  `Data` LONGBLOB NOT NULL,
  `Caption` VARCHAR(255),
  `CreatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ID`),
  UNIQUE KEY `uq_doc_img` (`DocID`, `Placeholder`),
  CONSTRAINT `fk_doc_img` FOREIGN KEY (`DocID`)
    REFERENCES `documentation` (`ID`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ----------------------------------------------------------------------
-- documentation_revision — ревизии статей. Каждое сохранение добавляет
-- строку; по двум ревизиям вычисляются изменения для истории обновлений.
-- ----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `documentation_revision` (
  `ID` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `DocID` INT UNSIGNED NOT NULL,
  `RevNo` INT NOT NULL,
  `Title` VARCHAR(255) NOT NULL DEFAULT '',
  `Section` VARCHAR(100) NOT NULL DEFAULT 'Общее',
  `Content` MEDIUMTEXT,
  `Comment` VARCHAR(255) NULL,
  `Origin` ENUM('edit','github','restore') NOT NULL DEFAULT 'edit',
  `SavedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `SavedBy` VARCHAR(255) NULL,
  PRIMARY KEY (`ID`),
  UNIQUE KEY `uq_rev` (`DocID`, `RevNo`),
  CONSTRAINT `fk_rev_doc` FOREIGN KEY (`DocID`)
    REFERENCES `documentation` (`ID`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ----------------------------------------------------------------------
-- doc_change_entry — записи об обновлениях и их состояние. Каждая
-- предложенная запись: откуда взялась, подтверждена ли, в какую строку
-- programs_changes записана. Уникальность (ProgramID, TextHash) защищает
-- от повторов.
-- ----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `doc_change_entry` (
  `ID` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `ProgramID` INT UNSIGNED NOT NULL,
  `DocID` INT UNSIGNED NULL,
  `RevID` INT UNSIGNED NULL,
  `Text` TEXT,
  `TextHash` CHAR(32) NOT NULL,
  `Origin` ENUM('changelog','diff','manual','release','issue') NOT NULL DEFAULT 'diff',
  `Status` ENUM('pending','approved','rejected') NOT NULL DEFAULT 'pending',
  `ChangeID` INT UNSIGNED NULL,
  `Replaced` INT NOT NULL DEFAULT 0,
  `EntryDate` DATETIME NULL COMMENT 'дата записи (дата релиза GitHub или задачи issues)',
  `CreatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `CreatedBy` VARCHAR(255) NULL,
  `DecidedAt` DATETIME NULL,
  `DecidedBy` VARCHAR(255) NULL,
  PRIMARY KEY (`ID`),
  UNIQUE KEY `uq_change_hash` (`ProgramID`, `TextHash`),
  KEY `idx_change_status` (`Status`, `ProgramID`),
  CONSTRAINT `fk_change_doc` FOREIGN KEY (`DocID`)
    REFERENCES `documentation` (`ID`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ----------------------------------------------------------------------
-- program_repo — источники технической документации: привязка
-- «программа — репозиторий GitHub». Токен доступа хранится только
-- в локальном config.ini, не в базе.
-- ----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `program_repo` (
  `ID` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `ProgramID` INT UNSIGNED NOT NULL,
  `Owner` VARCHAR(100) NOT NULL,
  `Repo` VARCHAR(100) NOT NULL,
  `Branch` VARCHAR(100) NOT NULL DEFAULT 'main',
  `Path` VARCHAR(500) NOT NULL DEFAULT '',
  `Include` VARCHAR(255) NOT NULL DEFAULT '*.md',
  `LastCommitSha` CHAR(40) NULL,
  `LastSyncAt` DATETIME NULL,
  `CreatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ID`),
  KEY `idx_repo_program` (`ProgramID`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ----------------------------------------------------------------------
-- app_user — пользователи входа по паролю (шаги 9.1 и 11.1). В базе хранится
-- только хеш пароля (scrypt, алгоритм и параметры записаны в той же строке);
-- для пользователей, вошедших по общей таблице «Пользователи» БД
-- (auth.source = db), вместо хеша записан маркер external-db.
-- Name — подпись статей, ревизий и решений по записям.
-- Role: admin — администратор (редактирование и настройки), editor —
-- только чтение (шаг 11.1: чтение — любая роль, редактирование — администратор).
-- ----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `app_user` (
  `ID` INT UNSIGNED NOT NULL AUTO_INCREMENT,
  `Login` VARCHAR(64) NOT NULL,
  `PasswordHash` VARCHAR(255) NOT NULL,
  `Name` VARCHAR(255) NOT NULL,
  `Role` ENUM('admin','editor') NOT NULL DEFAULT 'editor',
  `CreatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (`ID`),
  UNIQUE KEY `uq_user_login` (`Login`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- ----------------------------------------------------------------------
-- app_session — сеансы входа (шаг 9.1). В базе хранится только SHA-256
-- случайного токена сеанса и срок действия; сам токен — в cookie браузера.
-- ----------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS `app_session` (
  `TokenHash` CHAR(64) NOT NULL,
  `UserID` INT UNSIGNED NOT NULL,
  `CreatedAt` DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `ExpiresAt` DATETIME NOT NULL,
  PRIMARY KEY (`TokenHash`),
  KEY `idx_session_user` (`UserID`),
  CONSTRAINT `fk_session_user` FOREIGN KEY (`UserID`)
    REFERENCES `app_user` (`ID`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
