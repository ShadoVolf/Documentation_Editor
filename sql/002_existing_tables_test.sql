-- 002_existing_tables_test.sql — тестовая схема существующих таблиц программ.
--
-- Используется только в тестах и при аудите (tools/db_audit.py): копия
-- определений `programs_type` и `programs_changes` из рабочей базы
-- (раздел 2.2 плана). Рабочая база этим скриптом не создаётся и не
-- изменяется — таблицы уже существуют.
--
-- Ключевые свойства: движок MyISAM, кодировка cp1251, столбец Date
-- без DEFAULT CURRENT_TIMESTAMP (не заполняется при вставке), но с
-- ON UPDATE CURRENT_TIMESTAMP (перезаписывается при изменении строки).

CREATE TABLE IF NOT EXISTS `programs_changes` (
  `ID` INTEGER(10) UNSIGNED NOT NULL AUTO_INCREMENT,
  `ProgramID` INTEGER(11) DEFAULT NULL,
  `Text` TEXT COLLATE cp1251_general_ci,
  `Date` TIMESTAMP NULL DEFAULT NULL ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY USING BTREE (`ID`)
) ENGINE=MyISAM
AUTO_INCREMENT=110 CHARACTER SET 'cp1251' COLLATE 'cp1251_general_ci';

CREATE TABLE IF NOT EXISTS `programs_type` (
  `ID` INTEGER(11) UNSIGNED NOT NULL AUTO_INCREMENT,
  `Name` CHAR(30) COLLATE cp1251_general_ci DEFAULT NULL,
  `File` CHAR(30) COLLATE cp1251_general_ci DEFAULT NULL,
  `Note` CHAR(50) COLLATE cp1251_general_ci DEFAULT NULL,
  `History` LONGTEXT COLLATE cp1251_general_ci,
  `Soft_ID` INTEGER(11) DEFAULT NULL,
  PRIMARY KEY USING BTREE (`ID`),
  UNIQUE KEY `ID` USING BTREE (`ID`)
) ENGINE=MyISAM
AUTO_INCREMENT=25 CHARACTER SET 'cp1251' COLLATE 'cp1251_general_ci';
